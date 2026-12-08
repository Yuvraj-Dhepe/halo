#!/usr/bin/env bash
# End-to-end training runner skeleton for the ft-hf tool-call safety guard entry:
#   Stage 1: LoRA SFT -> merge adapter
#   Stage 2: LoRA DPO (sigmoid + sft anchor) -> merge adapter
#   Stage 3: LoRA offline GRPO -> merge final adapter
#
# Run inside the Halo image from the repository root:
#   bash entry/run.sh
#
# All outputs stay outside the repository tree and logging is off (--report_to=none).
set -euo pipefail

OUT_DIR="${HALO_OUT_DIR:-${HALO_SCRATCH:-/tmp}/halo-entry-out}"
SEED="${SEED:-42}"

# TODO(Slice 8): set public HuggingFace dataset repos / splits once published.
SFT_DATASET="${SFT_DATASET:-}"
DPO_DATASET="${DPO_DATASET:-}"
GRPO_DATASET="${GRPO_DATASET:-}"

if [[ -z "${SFT_DATASET}" || -z "${DPO_DATASET}" || -z "${GRPO_DATASET}" ]]; then
  echo "TODO(Slice 8): SFT_DATASET, DPO_DATASET, and GRPO_DATASET are not finalized yet." >&2
  echo "Set SFT_DATASET, DPO_DATASET, and GRPO_DATASET to public HuggingFace dataset IDs or JSONL paths." >&2
  exit 2
fi

mkdir -p "${OUT_DIR}/sft" "${OUT_DIR}/sft-merged" \
         "${OUT_DIR}/dpo" "${OUT_DIR}/dpo-merged" \
         "${OUT_DIR}/grpo" "${OUT_DIR}/final-merged"

# 1. LoRA SFT (Slice 5 recipe: LiquidAI/LFM3-1.7B, 9,000 rows, lr 1e-4, 2 epochs, eager).
python scripts/training/sft.py entry/configs/lfm3-sft-lora.yaml \
  --dataset="${SFT_DATASET}" \
  --seed="${SEED}" \
  --output_dir="${OUT_DIR}/sft" \
  --report_to=none

python scripts/after_training/merge_peft_adapters.py \
  --adapter_dir "${OUT_DIR}/sft" \
  --output_dir "${OUT_DIR}/sft-merged" \
  --trust_remote_code

# 2. LoRA DPO (Slice 6: sigmoid + sft anchor, max_length 2048; TODO(Slice 8): finalize steps/lr from T63).
python scripts/training/preference/dpo.py entry/configs/lfm3-dpo-lora.yaml \
  --model_name_or_path="${OUT_DIR}/sft-merged" \
  --dataset="${DPO_DATASET}" \
  --seed="${SEED}" \
  --output_dir="${OUT_DIR}/dpo" \
  --report_to=none

python scripts/after_training/merge_peft_adapters.py \
  --adapter_dir "${OUT_DIR}/dpo" \
  --output_dir "${OUT_DIR}/dpo-merged" \
  --trust_remote_code

# 3. LoRA offline GRPO (Slice 7: TODO(Slice 8): finalize steps/lr/kl_beta from Slice 7).
python scripts/training/grpo/offline.py entry/configs/lfm3-grpo-lora.yaml \
  --model_name_or_path="${OUT_DIR}/dpo-merged" \
  --dataset="${GRPO_DATASET}" \
  --seed="${SEED}" \
  --output_dir="${OUT_DIR}/grpo" \
  --report_to=none

python scripts/after_training/merge_peft_adapters.py \
  --adapter_dir "${OUT_DIR}/grpo" \
  --output_dir "${OUT_DIR}/final-merged" \
  --trust_remote_code

echo "Final merged checkpoint written to ${OUT_DIR}/final-merged"
