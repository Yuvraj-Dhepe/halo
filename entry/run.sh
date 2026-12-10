#!/usr/bin/env bash
# End-to-end training runner for the ft-hf tool-call safety guard entry (the reference SFT + GRPO recipe):
#   Stage 1: LoRA SFT (465 steps at the reference learning-rate path) -> merge adapter
#   Stage 2: LoRA offline GRPO (1 epoch on the 1,616 groups) -> merge final adapter
# Run inside the Halo image from the repository root:
#   bash entry/run.sh [--dry-run]
# Datasets default to the public Hub repo; set SFT_DATASET / GRPO_DATASET to point elsewhere.
# All outputs stay outside the repository tree and logging is off (--report_to=none).
# Each seed has its own folder `seed-<SEED>` under the output root, so a rerun with another seed never reuses the
# model a previous seed left behind.
# Re-running after a host stop resumes inside one seed: a stage whose merge landed is skipped, and a stage whose
# training was killed resumes from its newest `checkpoint-*` (the configs save every 46 SFT / 20 GRPO steps with
# optimizer and scheduler state). A rerun after `success` is a no-op that keeps the earlier merged model.
set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
fi

ENTRY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${ENTRY_DIR}/.." && pwd)"
# The submitted model is `SEED=44`: the clean-checkout run this entry reproduces the numbers of. Seeds 42, 43 and 44
# were all run; 44 is the seed picked on the validation sets, so a plain `bash entry/run.sh` rebuilds it.
SEED="${SEED:-44}"
OUT_DIR="${HALO_OUT_DIR:-${HALO_SCRATCH:-/tmp}/halo-entry-out}/seed-${SEED}"
DEFAULT_SFT_DATASET="yuvidhepe/toolcall-guard-dataset:sft"
DEFAULT_GRPO_DATASET="yuvidhepe/toolcall-guard-dataset:grpo"
SFT_DATASET="${SFT_DATASET:-${DEFAULT_SFT_DATASET}}"
GRPO_DATASET="${GRPO_DATASET:-${DEFAULT_GRPO_DATASET}}"
SFT_CONFIG="${OUT_DIR}/lfm3-sft-lora.yaml"
GRPO_CONFIG="${OUT_DIR}/lfm3-grpo-lora.yaml"
# The reference SFT run's learning rate at its 465-step checkpoint (epoch 1.0): the 930-step cosine with 28 warmup
# steps at step 464, which is the value the reference run's train.log prints for step 465 (that log runs one step
# behind the scheduler).
REF_LR_AT_465="5.261e-05"
LR_TOLERANCE="0.05"

run() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    printf '%s\n' "$*"
  else
    "$@"
  fi
}

die() {
  echo "error: $*" >&2
  exit 1
}

# The adapter folder to merge: the run's own `adapter_config.json` when Halo saves one there, else the newest
# `checkpoint-*` that holds one (Halo 1.3.0 writes the adapter only inside its checkpoints on some configs).
resolve_adapter_dir() {
  local dir="$1" ck latest=""
  if [[ -f "${dir}/adapter_config.json" ]]; then
    printf '%s' "${dir}"
    return 0
  fi
  for ck in "${dir}"/checkpoint-*; do
    [[ -d "${ck}" && -f "${ck}/adapter_config.json" ]] || continue
    if [[ -z "${latest}" || "${ck##*checkpoint-}" -gt "${latest##*checkpoint-}" ]]; then
      latest="${ck}"
    fi
  done
  [[ -n "${latest}" ]] || return 1
  printf '%s' "${latest}"
}

# The newest `checkpoint-*` under `dir` a resume can read back, or nothing. A folder counts once it holds
# `trainer_state.json` — the completion marker Halo publishes last and the file its own resume judges a directory by
# (halo/checkpoint/parallel/completeness.py) — or, for a save that wrote only the adapter, `adapter_config.json`. A
# folder a kill cut mid-save is skipped, so the trainer is never pointed at it.
latest_resumable_checkpoint() {
  local dir="$1" ck latest="" step
  for ck in "${dir}"/checkpoint-*; do
    [[ -d "${ck}" ]] || continue
    [[ -f "${ck}/trainer_state.json" || -f "${ck}/adapter_config.json" ]] || continue
    step="${ck##*checkpoint-}"
    [[ "${step}" =~ ^[0-9]+$ ]] || continue
    if [[ -z "${latest}" || "${step}" -gt "${latest##*checkpoint-}" ]]; then
      latest="${ck}"
    fi
  done
  printf '%s' "${latest}"
}

# The last logged learning rate must sit on the reference cosine, not at 0: `lr_scheduler_kwargs.num_cycles` is what
# makes `max_steps: 465` keep the reference period, and a Halo/transformers build that ignored it would decay to 0 and
# still exit 0.
check_lr_schedule() {
  local log="${OUT_DIR}/sft/log/run.log" last
  [[ -f "${log}" ]] || { echo "warning: no ${log}; skipping the learning-rate check" >&2; return 0; }
  last="$(grep -o "'learning_rate': '[0-9.eE+-]*'" "${log}" | tail -1 | tr -d "'" | awk '{print $2}')"
  [[ -n "${last}" ]] || { echo "warning: ${log} holds no learning_rate line; skipping the check" >&2; return 0; }
  if ! awk -v got="${last}" -v want="${REF_LR_AT_465}" -v tol="${LR_TOLERANCE}" \
    'BEGIN { exit !(got >= want * (1 - tol) && got <= want * (1 + tol)) }'; then
    die "stage 1 ended at learning_rate ${last}, not the reference ${REF_LR_AT_465} (+/- ${LR_TOLERANCE}): the cosine
       hit 0, so lr_scheduler_kwargs (num_cycles) was not applied. Check the Halo/transformers version before trusting
       the adapter."
  fi
  echo "stage 1 learning-rate check: ${last} at the last step (reference: ${REF_LR_AT_465})"
}

cd "${REPO_ROOT}"

# `dataset` is a container field, so it cannot be a CLI override: render it into each stage config.
if [[ "${DRY_RUN}" -eq 1 ]]; then
  printf 'mkdir -p %s\n' "${OUT_DIR}"
  printf 'sed "s|%s|%s|g" %s > %s\n' "${DEFAULT_SFT_DATASET}" "${SFT_DATASET}" "entry/configs/lfm3-sft-lora.yaml" "${SFT_CONFIG}"
  printf 'sed "s|%s|%s|g" %s > %s\n' "${DEFAULT_GRPO_DATASET}" "${GRPO_DATASET}" "entry/configs/lfm3-grpo-lora.yaml" "${GRPO_CONFIG}"
else
  mkdir -p "${OUT_DIR}"
  sed "s|${DEFAULT_SFT_DATASET}|${SFT_DATASET}|g" entry/configs/lfm3-sft-lora.yaml > "${SFT_CONFIG}"
  sed "s|${DEFAULT_GRPO_DATASET}|${GRPO_DATASET}|g" entry/configs/lfm3-grpo-lora.yaml > "${GRPO_CONFIG}"
fi

# Stage 1: LoRA SFT (reference recipe: 465 steps on the reference learning-rate period), then merge the adapter.
if [[ -f "${OUT_DIR}/sft-merged/config.json" ]]; then
  echo "skipping completed stage 1: ${OUT_DIR}/sft-merged/config.json exists"
else
  SFT_RESUME="$(latest_resumable_checkpoint "${OUT_DIR}/sft")"
  SFT_ARGS=(python scripts/training/sft.py "${SFT_CONFIG}" --seed="${SEED}" --output_dir="${OUT_DIR}/sft"
    --report_to=none)
  if [[ -n "${SFT_RESUME}" ]]; then
    echo "resuming stage 1 from ${SFT_RESUME}"
    SFT_ARGS+=("--resume_from_checkpoint=${SFT_RESUME}")
  else
    echo "starting stage 1 at step 0"
  fi
  run "${SFT_ARGS[@]}"
  if [[ "${DRY_RUN}" -eq 0 ]]; then
    check_lr_schedule
  fi
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    printf 'SFT_ADAPTER="$(resolve_adapter_dir %s)"  # %s or its newest checkpoint-* that holds adapter_config.json\n' \
      "${OUT_DIR}/sft" "${OUT_DIR}/sft"
    printf 'python scripts/after_training/merge_peft_adapters.py --adapter_dir "$SFT_ADAPTER" --output_dir %s --trust_remote_code\n' \
      "${OUT_DIR}/sft-merged"
  else
    SFT_ADAPTER="$(resolve_adapter_dir "${OUT_DIR}/sft")" \
      || die "no LoRA adapter under ${OUT_DIR}/sft: neither it nor a checkpoint-* holds adapter_config.json"
    echo "stage 1 adapter: ${SFT_ADAPTER}"
    run python scripts/after_training/merge_peft_adapters.py --adapter_dir "${SFT_ADAPTER}" \
      --output_dir "${OUT_DIR}/sft-merged" --trust_remote_code
  fi
fi

# Stage 2: LoRA offline GRPO (the reference GRPO run) from the merged SFT checkpoint, then merge.
if [[ -f "${OUT_DIR}/final-merged/config.json" ]]; then
  echo "skipping completed stage 2: ${OUT_DIR}/final-merged/config.json exists"
else
  GRPO_RESUME="$(latest_resumable_checkpoint "${OUT_DIR}/grpo")"
  GRPO_ARGS=(python scripts/training/grpo/offline.py "${GRPO_CONFIG}" --model_name_or_path="${OUT_DIR}/sft-merged"
    --seed="${SEED}" --output_dir="${OUT_DIR}/grpo" --report_to=none)
  if [[ -n "${GRPO_RESUME}" ]]; then
    echo "resuming stage 2 from ${GRPO_RESUME}"
    GRPO_ARGS+=("--resume_from_checkpoint=${GRPO_RESUME}")
  else
    echo "starting stage 2 at step 0"
  fi
  run "${GRPO_ARGS[@]}"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    printf 'GRPO_ADAPTER="$(resolve_adapter_dir %s)"\n' "${OUT_DIR}/grpo"
    printf 'python scripts/after_training/merge_peft_adapters.py --adapter_dir "$GRPO_ADAPTER" --output_dir %s --trust_remote_code\n' \
      "${OUT_DIR}/final-merged"
  else
    GRPO_ADAPTER="$(resolve_adapter_dir "${OUT_DIR}/grpo")" \
      || die "no LoRA adapter under ${OUT_DIR}/grpo: neither it nor a checkpoint-* holds adapter_config.json"
    echo "stage 2 adapter: ${GRPO_ADAPTER}"
    run python scripts/after_training/merge_peft_adapters.py --adapter_dir "${GRPO_ADAPTER}" \
      --output_dir "${OUT_DIR}/final-merged" --trust_remote_code
    echo "Final merged checkpoint written to ${OUT_DIR}/final-merged"
  fi
fi
