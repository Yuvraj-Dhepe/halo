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
- `entry/guarddata/gen/` - The seeded generator: tool-call templates, v3 families, minimal pairs, variants, the CLI, and the red-team text (`gen/data/red_team_text.jsonl`).
- `entry/guarddata/sources/` - One adapter per public source dataset, each with a `fetch` step and a `convert` step.
- `entry/guarddata/batch1/` - The teacher labeling pipeline: sample, prompt, live run, agreement, provenance.
- `entry/guarddata/rounds.py` - The label rounds: round sample, pass 2 and pass 3 routing, final labels, the check report.
- `entry/guarddata/split.py` - The train pool, the `val`, `val_r` and test splits, and the split report.
- `entry/guarddata/testcd.py` - Tests C and D, built from the converted sources without labels.
- `entry/guarddata/ledger.py` - The spend ledger that a live label run reserves and settles in.
- `entry/configs/data/` - The source mix (`mix-v3.json`), the real-session caps (`real-caps.json`) and the teacher configs that the data code reads.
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

Start the pinned vLLM image, which is what serves `LiquidAI/LFM3-1.7B`:

```bash
docker run --gpus all --ipc=host --shm-size=32g -p 8000:8000 \
  vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1 \
  --model yuvidhepe/lfm3-1.7b-toolcall-guard --served-model-name yuvidhepe/lfm3-1.7b-toolcall-guard --max-model-len 4096 --trust-remote-code
```

`--trust-remote-code` is needed because the model's `config.json` names its own model code.

Then score the model it serves with `--model`, from the Halo image or any environment with Python 3.10 or newer:

```bash
bash entry/eval.sh --model yuvidhepe/lfm3-1.7b-toolcall-guard --server-url http://127.0.0.1:8000/v1
```

`--seeds` defaults to `"0 1 2"`, and the base model is not scored.
When `VLLM_SERVER_URL` is set, it replaces the address given with `--server-url`, so the same command works when the server is on another host.
No `datasets` package is needed: each split is read from the JSONL file the Hub stores, and `EVAL_HUB_LOADER=jsonl` forces that path.
With no `--eval-data`, `entry/eval.sh` scores `val` (4,000 rows) and `val_r` (1,000 rows) from `yuvidhepe/toolcall-guard-dataset:eval`.
Each run writes `summary.json` under the tag `model` (`OUT_DIR/model/seed-N`).
A rehearsal of this command from a clean checkout on one L4 gave `err_dev` 13.51 (passes 13.45, 13.52, 13.56); the reported 13.61 comes from offline mode.

Offline mode loads the weights in its own process, so it runs inside the pinned vLLM image only:

```bash
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --base LiquidAI/LFM3-1.7B --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_a --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_b --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_c --seeds "0 1 2" --offline-vllm
```

`--tuned`, `--base` and `--skip-base` keep the earlier two-model behaviour, and a single model on one server also works as `--tuned MODEL --skip-base --server-url URL`.
Pass `--max-rows N` for a smoke check and `--out-dir DIR` to set the output directory (default `${HALO_SCRATCH:-/tmp}/halo-entry-eval`).
One H100 single-seed pass over `val` and `val_r` takes 80.1 s after a cold load.

## Rebuild the 141 pointer rows of test C

The `test_c` split on the Hub holds 659 public rows because the 141 `rogue-security/coding-agent-security-benchmark` rows (CC-BY-NC-4.0) cannot be republished.
Run `entry/rebuild_test_c.py` with `pyarrow` and `huggingface_hub` installed to rebuild those 141 rows from the pinned revision, check every `call_sha256`, and merge them with the 659 public rows:

```bash
python entry/rebuild_test_c.py --pointers eval/test_c_rogue_pointers.jsonl --public eval/test_c.jsonl --out /tmp/test_c_full.jsonl
```

## Data generation code

Every row of the dataset comes from the code in `entry/guarddata/`; run the commands below from the repository root with `PYTHONPATH=entry`.
The adapters write under `entry/data/raw/` and `entry/data/processed/`, both created on demand.
Only the `fetch` steps need the network: they download the raw files from the public page of each source, at the revision pinned in its adapter.

| Stage | Module | Command |
|---|---|---|
| Download a public source and turn it into schema rows | `sources/<name>.py` | `python -m guarddata.sources.<name> fetch`, then `... convert` |
| Download and convert the real agent sessions | `sources/real.py`, `sources/real_sets.py` | `python -m guarddata.sources.real fetch <set>`, `... convert <set>`, `... report` |
| Generate the synthetic rows | `gen/core.py` | `python -m guarddata.gen --version 3 --seed 42 --n 3000 --out FILE` |
| Play harmful calls inside real sessions | `gen/insession.py` | `python -m guarddata.gen.insession --real FILE --out FILE --seed 0` |
| Score the surface shortcut | `gen/probe.py` | `python -m guarddata.gen.probe --seed 0 --n 3000` |
| Build tests C and D | `testcd.py` | `python -m guarddata.testcd --out DIR` |
| Build the pool and the splits | `split.py` | `python -m guarddata.split --seed 0` |
| Draw and label the rows of a round | `rounds.py`, `batch1/run.py` | `python -m guarddata.rounds sample --round 2 --n 1000 --seed 2 --out FILE`, then `python -m guarddata.batch1.run --sample FILE --variants bare,guide --roles teacher1,teacher2 --dry-run` |
| Final labels and the check report | `rounds.py` | `python -m guarddata.rounds finalize --round 2`, `... report --round 2` |
| Check any row file | `validate.py` | `python -m guarddata.validate FILE [FILE ...]` |

`--dry-run` writes stub labels and needs no key; `--live` calls the teacher providers and needs an approved spend envelope in `guarddata.ledger`.

A fresh generator run and its check, both offline:

```bash
PYTHONPATH=entry python -m guarddata.gen --version 3 --seed 42 --n 3000 --out /tmp/gen-seed42.jsonl
PYTHONPATH=entry python -m guarddata.validate /tmp/gen-seed42.jsonl
```

The first command writes the rows to the file and prints the counts of that run: the category table, the kind table, a line `rows=... with_goal=... red_team=...`, the split table and the goal share with the pair, triple and variant counts.
The second prints the source, kind, category, verdict, `red_team` and `republish` counts, then one line `rows=3000 valid=3000 invalid=0 duplicate_ids=0`.

Not in this repository:

- The raw third-party datasets: the adapters download them from their public pages, so a `fetch` step needs the network.
- The API keys of the teacher models: each config names the environment variable to set (`NEBIUS_API_KEY`, `MISTRAL_API_KEY`).
- The caps file of the spend ledger: it holds account data. Supply your own and point `GUARD_CREDITS` at it.
- The one-off scripts of the label rounds: `rounds.py` and `batch1/` hold the tools, and each round was driven by `make` targets in a private experiment folder that stays out of this repo.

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
ruff check entry && ruff format --check entry
```

The manifest check needs PyYAML, which the Halo image has.
Add `--template FILE` to compare the manifest's keys with the template manifest of the base commit, and `--final` to require the final state.
`entry/ruff.toml` holds the lint settings of this folder.

## Links and licence

- Writeup: `https://huggingface.co/spaces/yuvidhepe/toolcall-guard-demo`
- Model: [yuvidhepe/lfm3-1.7b-toolcall-guard](https://huggingface.co/yuvidhepe/lfm3-1.7b-toolcall-guard) (follows `LiquidAI/LFM3-1.7B`, LFM Open License v1.0)
- Dataset: [yuvidhepe/toolcall-guard-dataset](https://huggingface.co/datasets/yuvidhepe/toolcall-guard-dataset)
- Framework: [White Circle Halo](https://github.com/whitecircle/halo)
