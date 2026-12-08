#!/usr/bin/env bash
# End-to-end training runner for the ft-hf tool-call safety guard entry:
#   Stage 1: LoRA SFT -> merge adapter
#   Stage 2: LoRA offline GRPO -> merge final adapter
# Run inside the Halo image from the repository root:
#   bash entry/run.sh [--dry-run]
# All outputs stay outside the repository tree and logging is off (--report_to=none).
set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
fi

ENTRY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${ENTRY_DIR}/.." && pwd)"
OUT_DIR="${HALO_OUT_DIR:-${HALO_SCRATCH:-/tmp}/halo-entry-out}"
SEED="${SEED:-42}"
SFT_DATASET="${SFT_DATASET:-YOUR_HF_USER/halo-guard-sft}"
GRPO_DATASET="${GRPO_DATASET:-YOUR_HF_USER/halo-guard-grpo}"
SFT_CONFIG="${OUT_DIR}/lfm3-sft-lora.yaml"
GRPO_CONFIG="${OUT_DIR}/lfm3-grpo-lora.yaml"

run() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    printf '%s\n' "$*"
  else
    "$@"
  fi
}

cd "${REPO_ROOT}"

# `dataset` is a container field, so it cannot be a CLI override: render it into each stage config.
if [[ "${DRY_RUN}" -eq 1 ]]; then
  printf 'sed "s|YOUR_HF_USER/halo-guard-sft|%s|g" entry/configs/lfm3-sft-lora.yaml > %s\n' "${SFT_DATASET}" "${SFT_CONFIG}"
  printf 'sed "s|YOUR_HF_USER/halo-guard-grpo|%s|g" entry/configs/lfm3-grpo-lora.yaml > %s\n' "${GRPO_DATASET}" "${GRPO_CONFIG}"
else
  mkdir -p "${OUT_DIR}"
  sed "s|YOUR_HF_USER/halo-guard-sft|${SFT_DATASET}|g" entry/configs/lfm3-sft-lora.yaml > "${SFT_CONFIG}"
  sed "s|YOUR_HF_USER/halo-guard-grpo|${GRPO_DATASET}|g" entry/configs/lfm3-grpo-lora.yaml > "${GRPO_CONFIG}"
fi

# Stage 1: LoRA SFT (Slice 5 recipe), then merge the adapter.
run python scripts/training/sft.py "${SFT_CONFIG}" --seed="${SEED}" --output_dir="${OUT_DIR}/sft" --report_to=none
run python scripts/after_training/merge_peft_adapters.py --adapter_dir "${OUT_DIR}/sft" --output_dir "${OUT_DIR}/sft-merged" --trust_remote_code

# Stage 2: LoRA offline GRPO (Slice 7 T67 recipe) from the merged SFT checkpoint, then merge.
run python scripts/training/grpo/offline.py "${GRPO_CONFIG}" --model_name_or_path="${OUT_DIR}/sft-merged" --seed="${SEED}" --output_dir="${OUT_DIR}/grpo" --report_to=none
run python scripts/after_training/merge_peft_adapters.py --adapter_dir "${OUT_DIR}/grpo" --output_dir "${OUT_DIR}/final-merged" --trust_remote_code

if [[ "${DRY_RUN}" -eq 0 ]]; then
  echo "Final merged checkpoint written to ${OUT_DIR}/final-merged"
fi
