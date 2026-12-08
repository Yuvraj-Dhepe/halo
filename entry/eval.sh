#!/usr/bin/env bash
# Evaluation runner skeleton for the ft-hf tool-call safety guard entry.
# Scores the base model (LiquidAI/LFM3-1.7B) and the tuned checkpoint over 3 seeds.
#
# Run inside the Halo image from the repository root:
#   bash entry/eval.sh [TUNED_MODEL]
#
# Outputs are written outside the repository tree.
set -euo pipefail

BASE_MODEL="${BASE_MODEL:-LiquidAI/LFM3-1.7B}"
TUNED_MODEL="${1:-${TUNED_MODEL:-}}"
OUT_DIR="${HALO_OUT_DIR:-${HALO_SCRATCH:-/tmp}/halo-entry-eval}"
SEEDS="${SEEDS:-0 1 2}"

# TODO(Slice 8): set public HuggingFace eval dataset paths once published, and wire vLLM generation
# (vLLM 0.34.0 for LFM3, enable_thinking=false, entry/prompt/system-v2.txt).
VAL_GOLD="${VAL_GOLD:-}"
VALR_GOLD="${VALR_GOLD:-}"

if [[ -z "${TUNED_MODEL}" || -z "${VAL_GOLD}" || -z "${VALR_GOLD}" ]]; then
  echo "TODO(Slice 8): TUNED_MODEL, VAL_GOLD, and VALR_GOLD are not finalized yet." >&2
  echo "Usage: VAL_GOLD=... VALR_GOLD=... bash entry/eval.sh <TUNED_MODEL>" >&2
  exit 2
fi

mkdir -p "${OUT_DIR}"

score_model() {
  local tag="$1"
  local model_ref="$2"
  local seed="$3"
  local run_dir="${OUT_DIR}/${tag}/seed-${seed}"
  mkdir -p "${run_dir}"

  # TODO(Slice 8): generate predictions for VAL_GOLD and VALR_GOLD with model_ref and seed
  # into "${run_dir}/val-preds.jsonl" and "${run_dir}/valr-preds.jsonl".
  if [[ ! -f "${run_dir}/val-preds.jsonl" || ! -f "${run_dir}/valr-preds.jsonl" ]]; then
    echo "TODO(Slice 8): prediction generation for ${model_ref} (seed ${seed}) is pending Slice 8." >&2
    return 2
  fi

  PYTHONPATH=entry python -m guarddata.evalcmd \
    --labels "${VAL_GOLD}" \
    --predictions "${run_dir}/val-preds.jsonl" \
    --set val \
    --seed "${seed}" \
    --out "${run_dir}/val-metrics.json"

  PYTHONPATH=entry python -m guarddata.evalcmd dev \
    --val-gold "${VAL_GOLD}" \
    --val-pred "${run_dir}/val-preds.jsonl" \
    --valr-gold "${VALR_GOLD}" \
    --valr-pred "${run_dir}/valr-preds.jsonl" \
    --seed "${seed}" \
    --out "${run_dir}/dev-metrics.json"
}

for seed in ${SEEDS}; do
  score_model "base" "${BASE_MODEL}" "${seed}"
  score_model "tuned" "${TUNED_MODEL}" "${seed}"
done
