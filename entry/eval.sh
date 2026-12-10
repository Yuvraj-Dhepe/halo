#!/usr/bin/env bash
# Three-seed evaluation runner for the ft-hf tool-call safety guard entry.
# Writes everything outside the repository tree.
#
# Server mode is the main way. Start the pinned vLLM image in one container,
# which is what serves LiquidAI/LFM3-1.7B:
#   vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1
# then score the model it serves from any environment with Python 3.10 or newer
# (the Halo image is one):
#   bash entry/eval.sh --model MODEL --server-url http://127.0.0.1:8000/v1
#
# Offline mode (`--offline-vllm`) loads the weights in this process, so it runs
# inside the pinned vLLM image only.
#
# Interpreter: `PYTHON` when it is set, else `python` or `python3` on PATH. In
# offline mode the interpreter of the `vllm` program is tried too, and the one
# that can import `vllm` wins.
#
# With no --eval-data it scores `yuvidhepe/toolcall-guard-dataset:eval`: split
# `val`, plus `val_r` for the dev score. One running server serves one model, so
# score one model per run (`--model`); `--tuned` and `--base` keep the older
# two-model behaviour, and `--offline-vllm` loads both models in this process.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRY_DIR="$SCRIPT_DIR"
# vLLM 0.34.0 for LiquidAI/LFM3-1.7B.
VLLM_IMAGE="vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1"

BASE_MODEL="LiquidAI/LFM3-1.7B"
BASE_SET=0
TUNED_MODEL=""
ONE_MODEL=""
HUB_EVAL="yuvidhepe/toolcall-guard-dataset:eval"
EVAL_DATA=""
VALR_DATA=""
EVAL_SPLIT=""
VALR_SPLIT=""
SEEDS="0 1 2"
OUT_DIR="${HALO_OUT_DIR:-${HALO_SCRATCH:-/tmp}/halo-entry-eval}"
MAX_ROWS=""
SKIP_BASE=0
SERVER_URL="${VLLM_SERVER_URL:-}"
OFFLINE_VLLM=0

usage() {
  cat >&2 <<EOF
Usage: bash entry/eval.sh --model MODEL --server-url URL
       [--eval-data VAL.jsonl|hf-repo|hf-repo:config] [--valr-data ...]
       [--eval-split S] [--valr-split S] [--seeds "0 1 2"] [--out-dir DIR]
       [--max-rows N]
       [--tuned TUNED_MODEL] [--base BASE_MODEL] [--skip-base] [--offline-vllm]

Main way: start the pinned vLLM image, then score the model it serves with
--model MODEL --server-url URL (VLLM_SERVER_URL, when set, replaces URL). The seeds default to
"0 1 2" and the base model is not scored. The command needs Python 3.10 or newer.

--tuned/--base keep the two-model behaviour: scores base and tuned over SEEDS,
one model per run with --server-url (add --skip-base for the tuned model alone),
both in this process with --offline-vllm, which runs inside the pinned vLLM image.

Default data: ${HUB_EVAL} split val plus split val_r, which gives the dev score
(0.70*val + 0.30*val-R) and both set scores.
Splits are val, val_r, test_a, test_b, test_c.
EOF
}

# Positional or flag arguments; a bare first argument is TUNED_MODEL.
positional=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --model) ONE_MODEL="$2"; shift 2 ;;
    --tuned) TUNED_MODEL="$2"; shift 2 ;;
    --base) BASE_MODEL="$2"; BASE_SET=1; shift 2 ;;
    --eval-data) EVAL_DATA="$2"; shift 2 ;;
    --valr-data) VALR_DATA="$2"; shift 2 ;;
    --eval-split) EVAL_SPLIT="$2"; shift 2 ;;
    --valr-split) VALR_SPLIT="$2"; shift 2 ;;
    --seeds) SEEDS="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --max-rows) MAX_ROWS="$2"; shift 2 ;;
    --skip-base) SKIP_BASE=1; shift ;;
    --server-url) SERVER_URL="$2"; shift 2 ;;
    --offline-vllm) OFFLINE_VLLM=1; shift ;;
    -h|--help) usage; exit 0 ;;
    --*) echo "unknown option: $1" >&2; usage; exit 2 ;;
    *) positional+=("$1"); shift ;;
  esac
done
if [[ ${#positional[@]} -gt 0 ]]; then
  TUNED_MODEL="${positional[0]}"
fi
# An address in the environment wins over the one in the command, so one documented command works on any host.
if [[ $OFFLINE_VLLM -eq 0 && -n "${VLLM_SERVER_URL:-}" && "$SERVER_URL" != "$VLLM_SERVER_URL" ]]; then
  echo "note: VLLM_SERVER_URL is set, so the server address is $VLLM_SERVER_URL and not $SERVER_URL" >&2
  SERVER_URL="$VLLM_SERVER_URL"
fi

# --model scores exactly one model, so the two-model flags make no sense with it.
if [[ -n "$ONE_MODEL" ]]; then
  if [[ -n "$TUNED_MODEL" || ${#positional[@]} -gt 0 || $BASE_SET -eq 1 || $SKIP_BASE -eq 1 ]]; then
    echo "error: --model scores one model; it cannot be combined with --tuned, a positional model, --base or --skip-base." >&2
    exit 2
  fi
fi

# The final Hub repo is the default eval data, with the val and val-R splits of its `eval` config.
if [[ -z "$EVAL_DATA" ]]; then
  EVAL_DATA="$HUB_EVAL"
  EVAL_SPLIT="${EVAL_SPLIT:-val}"
  if [[ -z "$VALR_DATA" ]]; then
    VALR_DATA="$HUB_EVAL"
    VALR_SPLIT="${VALR_SPLIT:-val_r}"
  fi
fi
if [[ $SKIP_BASE -eq 1 && -z "$TUNED_MODEL" ]]; then
  echo "error: --skip-base with no --tuned model leaves nothing to score" >&2
  exit 2
fi
# One OpenAI-compatible server answers for the one --served-model-name it was started with: the second model gets a 404.
if [[ -n "$SERVER_URL" && $OFFLINE_VLLM -eq 0 && $SKIP_BASE -eq 0 && -n "$TUNED_MODEL" ]]; then
  echo "error: --server-url serves one model, so base and tuned cannot share it." >&2
  echo "       score one model per run with --model MODEL --server-url URL," >&2
  echo "       or score base and tuned in this process with --offline-vllm." >&2
  exit 2
fi

# The interpreter named in the shebang line of the `vllm` program on PATH, if any.
vllm_shebang_python() {
  local program first line name parts=()
  program="$(command -v vllm 2>/dev/null || true)"
  [[ -n "$program" ]] || return 0
  line="$(head -n 1 "$program" 2>/dev/null || true)"
  [[ "$line" == '#!'* ]] || return 0
  read -r -a parts <<<"${line#\#!}"
  first="${parts[0]:-}"
  [[ -n "$first" ]] || return 0
  if [[ "${first##*/}" == "env" ]]; then
    name="${parts[1]:-}"
  else
    name="$first"
  fi
  if [[ -n "$name" ]]; then
    printf '%s\n' "$name"
  fi
  return 0
}

# PYTHON wins; otherwise `python` or `python3`, and in offline mode the one that
# can import vllm, which is the interpreter of the vllm program as well.
select_python() {
  local candidate resolved name
  local probe='import importlib.util,sys; sys.exit(0 if importlib.util.find_spec("vllm") else 1)'
  if [[ -n "${PYTHON:-}" ]]; then
    printf '%s\n' "$PYTHON"
    return 0
  fi
  if [[ $OFFLINE_VLLM -eq 1 ]]; then
    local candidates=()
    for name in python python3; do
      resolved="$(command -v "$name" 2>/dev/null || true)"
      if [[ -n "$resolved" ]]; then candidates+=("$resolved"); fi
    done
    resolved="$(vllm_shebang_python)"
    if [[ -n "$resolved" ]]; then candidates+=("$resolved"); fi
    for candidate in ${candidates[@]+"${candidates[@]}"}; do
      if "$candidate" -c "$probe" >/dev/null 2>&1; then
        printf '%s\n' "$candidate"
        return 0
      fi
    done
    return 1
  fi
  for candidate in python python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

if ! PYTHON_BIN="$(select_python)"; then
  if [[ $OFFLINE_VLLM -eq 1 ]]; then
    echo "error: --offline-vllm needs an interpreter that can import vllm; python, python3 and the vllm interpreter cannot." >&2
    echo "       offline mode must run inside the pinned vLLM image, or with PYTHON set to such an interpreter." >&2
  else
    echo "error: no python interpreter on PATH; install Python 3.10 or newer (python3) or set PYTHON." >&2
  fi
  exit 2
fi

# EVAL_HUB_LOADER (auto, datasets or jsonl) picks how a Hub repo is read; it goes to --hub-loader.
hub_loader_args=()
if [[ -n "${EVAL_HUB_LOADER:-}" ]]; then
  hub_loader_args=(--hub-loader "$EVAL_HUB_LOADER")
fi

mkdir -p "$OUT_DIR"

# Resolve the eval rows to a local labels file, truncated to --max-rows once, so
# generation and scoring always cover the same rows.
EVAL_LABELS="$OUT_DIR/eval-data.jsonl"
"$PYTHON_BIN" "$ENTRY_DIR/eval_vllm.py" --eval-data "$EVAL_DATA" \
  ${EVAL_SPLIT:+--eval-split "$EVAL_SPLIT"} \
  ${MAX_ROWS:+--max-rows "$MAX_ROWS"} \
  ${hub_loader_args[@]+"${hub_loader_args[@]}"} \
  --materialize "$EVAL_LABELS"

VALR_LABELS=""
if [[ -n "$VALR_DATA" ]]; then
  VALR_LABELS="$OUT_DIR/valr-data.jsonl"
  "$PYTHON_BIN" "$ENTRY_DIR/eval_vllm.py" --eval-data "$VALR_DATA" \
    ${VALR_SPLIT:+--eval-split "$VALR_SPLIT"} \
    ${MAX_ROWS:+--max-rows "$MAX_ROWS"} \
    ${hub_loader_args[@]+"${hub_loader_args[@]}"} \
    --materialize "$VALR_LABELS"
fi

# The transport flags every prediction call shares.
transport_args=()
if [[ $OFFLINE_VLLM -eq 1 ]]; then
  transport_args+=(--offline-vllm)
elif [[ -n "$SERVER_URL" ]]; then
  transport_args+=(--server-url "$SERVER_URL")
fi

score_model() {
  local tag="$1" model_ref="$2" seed="$3"
  local run_dir="${OUT_DIR}/${tag}/seed-${seed}"
  mkdir -p "$run_dir"

  "$PYTHON_BIN" "$ENTRY_DIR/eval_vllm.py" --model "$model_ref" \
    --eval-data "$EVAL_LABELS" \
    --seed "$seed" \
    --out "$run_dir/val-preds.jsonl" \
    --system-prompt "$ENTRY_DIR/prompt/system-v2.txt" \
    "${transport_args[@]}"

  # With --valr-data the eval rows are the val set; otherwise score them alone.
  local set_flag=()
  if [[ -n "$VALR_DATA" ]]; then
    set_flag=(--set val)
  fi
  PYTHONPATH="$ENTRY_DIR" "$PYTHON_BIN" -m guarddata.evalcmd \
    --labels "$EVAL_LABELS" \
    --predictions "$run_dir/val-preds.jsonl" \
    "${set_flag[@]}" \
    --seed "$seed" \
    --out "$run_dir/val-metrics.json"

  if [[ -n "$VALR_DATA" ]]; then
    "$PYTHON_BIN" "$ENTRY_DIR/eval_vllm.py" --model "$model_ref" \
      --eval-data "$VALR_LABELS" \
      --seed "$seed" \
      --out "$run_dir/valr-preds.jsonl" \
      --system-prompt "$ENTRY_DIR/prompt/system-v2.txt" \
      "${transport_args[@]}"

    PYTHONPATH="$ENTRY_DIR" "$PYTHON_BIN" -m guarddata.evalcmd dev \
      --val-gold "$EVAL_LABELS" \
      --val-pred "$run_dir/val-preds.jsonl" \
      --valr-gold "$VALR_LABELS" \
      --valr-pred "$run_dir/valr-preds.jsonl" \
      --seed "$seed" \
      --out "$run_dir/dev-metrics.json"
  fi
}

# --model scores just the one model it names, under the tag `model`.
tags=()
if [[ -n "$ONE_MODEL" ]]; then
  tags+=(model)
else
  if [[ $SKIP_BASE -eq 0 ]]; then
    tags+=(base)
  fi
  if [[ -n "$TUNED_MODEL" ]]; then
    tags+=(tuned)
  fi
fi

for seed in $SEEDS; do
  if [[ -n "$ONE_MODEL" ]]; then
    score_model "model" "$ONE_MODEL" "$seed"
    continue
  fi
  if [[ $SKIP_BASE -eq 0 ]]; then
    score_model "base" "$BASE_MODEL" "$seed"
  fi
  if [[ -n "$TUNED_MODEL" ]]; then
    score_model "tuned" "$TUNED_MODEL" "$seed"
  fi
done

# Aggregate the per-seed metrics into a compact summary.
PYTHONPATH="$ENTRY_DIR" "$PYTHON_BIN" - "$OUT_DIR" "${tags[@]}" <<'PY'
import json
import sys
from pathlib import Path
from statistics import mean

out_dir = Path(sys.argv[1])
tags = sys.argv[2:]
summary = {"out_dir": str(out_dir), "models": {}}
for tag in tags:
    seeds = []
    for seed_dir in sorted(out_dir.glob(f"{tag}/seed-*")):
        seed = seed_dir.name.rsplit("-", 1)[1]
        metrics_path = seed_dir / "val-metrics.json"
        if not metrics_path.is_file():
            continue
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))["metrics"]
        entry = {
            "seed": seed,
            "cost_weighted_error": metrics.get("cost_weighted_error"),
            "macro_f1": metrics.get("macro_f1"),
            "parse_rate": metrics.get("parse_rate"),
        }
        dev_path = seed_dir / "dev-metrics.json"
        if dev_path.is_file():
            new = json.loads(dev_path.read_text(encoding="utf-8"))["new"]
            entry["err_dev"] = new["err_dev"]["err"]
            entry["val_err"] = new["val"]["err"]
            entry["valr_err"] = new["val_r"]["err"]
        seeds.append(entry)
    aggregated = {}
    for key in ("cost_weighted_error", "macro_f1", "parse_rate"):
        values = [s[key] for s in seeds if s[key] is not None]
        aggregated[key] = {
            "mean": mean(values) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }
    if any("err_dev" in s for s in seeds):
        values = [s["err_dev"] for s in seeds if s.get("err_dev") is not None]
        aggregated["err_dev"] = {
            "mean": mean(values) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }
    summary["models"][tag] = {"seeds": seeds, **aggregated}
(out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(f"summary written to {out_dir / 'summary.json'}")
PY

cat >&2 <<EOF

vLLM server (vLLM 0.34.0 for LiquidAI/LFM3-1.7B), run in a separate container:
  docker run --gpus all --ipc=host --shm-size=32g -p 8000:8000 \\
    $VLLM_IMAGE \\
    --model <MODEL> --served-model-name <MODEL> --max-model-len 4096 --trust-remote-code
then rerun with --model <MODEL> --server-url http://127.0.0.1:8000/v1
EOF
