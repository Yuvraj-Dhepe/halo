#!/usr/bin/env bash
# entry/run.sh must survive a host stop. A stage whose merge landed is skipped, a stage that was killed resumes
# from its newest `checkpoint-*` instead of restarting at step 0, and the learning-rate guard still bites.
#  1. entry/run.sh parses
#  2. latest_resumable_checkpoint answers the highest-step checkpoint that holds trainer_state.json or
#     adapter_config.json, and nothing for an empty or half-written folder
#  3. run 1 (stubbed `python` that kills Stage 1 right after checkpoint-46) leaves sft/checkpoint-46 and exits non-zero
#  4. run 2 resumes Stage 1 from sft/checkpoint-46, merges, runs Stage 2, and writes final-merged/config.json
#  5. run 3 skips both completed stages and trains nothing
#  6. a killed Stage 2 resumes from grpo/checkpoint-20
#  7. a log whose last learning-rate line decayed away makes run.sh fail
#  8. two dry runs with different SEED and one HALO_OUT_DIR write to different folders
#
# No GPU, no vLLM, no network, no transformers: `python` is a stub on PATH. Run from the Halo repository root:
#   bash entry/tests/test_run_resume.sh
set -euo pipefail

cd "$(dirname "$0")/../.."
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
PASS=0

ok() {
  PASS=$((PASS + 1))
  printf 'ok %d - %s\n' "$PASS" "$1"
}

fail() {
  printf 'not ok - %s\n' "$1" >&2
  exit 1
}

expect_contains() { # text needle label
  case "$1" in
    *"$2"*) ok "$3" ;;
    *) fail "$3 (no '$2' in: $1)" ;;
  esac
}

# 1. syntax
bash -n entry/run.sh || fail "entry/run.sh parses"
ok "entry/run.sh parses"

# 2. latest_resumable_checkpoint, lifted out of run.sh so the helper is tested on its own
eval "$(sed -n '/^latest_resumable_checkpoint()/,/^}/p' entry/run.sh)"
mkdir -p "$TMP/ck/empty" "$TMP/ck/run/checkpoint-46" "$TMP/ck/run/checkpoint-92" "$TMP/ck/run/checkpoint-138" \
  "$TMP/ck/half/checkpoint-46"
[[ -z "$(latest_resumable_checkpoint "$TMP/ck/empty")" ]] || fail "no checkpoint in an empty folder"
[[ -z "$(latest_resumable_checkpoint "$TMP/ck/missing")" ]] || fail "no checkpoint in a missing folder"
touch "$TMP/ck/run/checkpoint-46/trainer_state.json" "$TMP/ck/run/checkpoint-92/trainer_state.json"
touch "$TMP/ck/run/checkpoint-138/adapter_config.json"
[[ "$(latest_resumable_checkpoint "$TMP/ck/run")" == "$TMP/ck/run/checkpoint-138" ]] \
  || fail "latest_resumable_checkpoint answers the highest step"
ok "latest_resumable_checkpoint answers the highest-step resumable checkpoint"
touch "$TMP/ck/half/checkpoint-46/model.safetensors"
[[ -z "$(latest_resumable_checkpoint "$TMP/ck/half")" ]] || fail "a half-written checkpoint is not resumable"
ok "latest_resumable_checkpoint skips a half-written checkpoint"

# The `python` the runner calls: it fakes the two training scripts and the merge, and can die mid-stage.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/python" <<'PY'
#!/usr/bin/env bash
# Stand-in for `python` in the run.sh resume test: logs each call, fakes checkpointing, can look killed.
set -euo pipefail
script="${1:-}"
shift || true
args=("$@")
OUT=""
RESUME=""
for ((i = 0; i < ${#args[@]}; i++)); do
  case "${args[i]}" in
    --output_dir=*) OUT="${args[i]#*=}" ;;
    --output_dir) OUT="${args[i + 1]}" ;;
    --resume_from_checkpoint=*) RESUME="${args[i]#*=}" ;;
  esac
done
[[ -n "${OUT}" ]] || { echo "stub python: no --output_dir in $*" >&2; exit 3; }
mkdir -p "${OUT}"
case "${script}" in
  *training/sft.py)
    printf 'sft resume=%s\n' "${RESUME}" >> "${STUB_LOG}"
    mkdir -p "${OUT}/log"
    printf "{'loss': '0.017', 'grad_norm': '0.25', 'learning_rate': '%s'}\n" "${STUB_LR:-5.261e-05}" \
      > "${OUT}/log/run.log"
    if [[ -n "${RESUME}" ]]; then
      mkdir -p "${OUT}/checkpoint-465"
      : > "${OUT}/checkpoint-465/trainer_state.json"
      : > "${OUT}/checkpoint-465/adapter_config.json"
      echo "stub: resumed sft from ${RESUME}, finished at step 465"
      exit 0
    fi
    mkdir -p "${OUT}/checkpoint-46"
    : > "${OUT}/checkpoint-46/trainer_state.json"
    : > "${OUT}/checkpoint-46/adapter_config.json"
    if [[ "${STUB_KILL_SFT:-0}" -eq 1 ]]; then
      echo "stub: killed after sft checkpoint-46" >&2
      exit 137
    fi
    echo "stub: sft finished at step 465"
    ;;
  *merge_peft_adapters.py)
    printf 'merge out=%s\n' "${OUT}" >> "${STUB_LOG}"
    : > "${OUT}/config.json"
    echo "stub: merged adapter into ${OUT}"
    ;;
  *training/grpo/offline.py)
    printf 'grpo resume=%s\n' "${RESUME}" >> "${STUB_LOG}"
    if [[ -n "${RESUME}" ]]; then
      mkdir -p "${OUT}/checkpoint-198"
      : > "${OUT}/checkpoint-198/trainer_state.json"
      : > "${OUT}/checkpoint-198/adapter_config.json"
      echo "stub: resumed grpo from ${RESUME}, finished at step 198"
      exit 0
    fi
    mkdir -p "${OUT}/checkpoint-20"
    : > "${OUT}/checkpoint-20/trainer_state.json"
    : > "${OUT}/checkpoint-20/adapter_config.json"
    if [[ "${STUB_KILL_GRPO:-0}" -eq 1 ]]; then
      echo "stub: killed after grpo checkpoint-20" >&2
      exit 137
    fi
    echo "stub: grpo finished at step 198"
    ;;
  *)
    echo "stub python: unexpected call ${script}" >&2
    exit 3
    ;;
esac
PY
chmod +x "$TMP/bin/python"
export STUB_LOG="$TMP/calls.log"
: > "${STUB_LOG}"

# 3. run 1: Stage 1 dies right after its first checkpoint, as the host stop on the reference run did
if PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/run" STUB_KILL_SFT=1 bash entry/run.sh >"$TMP/one.log" 2>&1; then
  fail "the killed run 1 exits non-zero"
fi
[[ -f "$TMP/run/seed-44/sft/checkpoint-46/trainer_state.json" ]] || fail "run 1 left sft/checkpoint-46"
grep -qx 'sft resume=' "${STUB_LOG}" || fail "run 1 starts Stage 1 at step 0"
[[ ! -e "$TMP/run/seed-44/final-merged/config.json" ]] || fail "run 1 wrote final-merged"
ok "the killed run 1 stops with sft/checkpoint-46 and no merged model"

# 4. run 2: the rerun resumes Stage 1 from that checkpoint and finishes both stages
PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/run" bash entry/run.sh >"$TMP/two.log" 2>&1 \
  || fail "run 2 exits 0: $(tail -3 "$TMP/two.log")"
TWO="$(cat "$TMP/two.log")"
expect_contains "$TWO" "resuming stage 1 from $TMP/run/seed-44/sft/checkpoint-46" "run 2 logs the Stage 1 resume"
grep -qx "sft resume=$TMP/run/seed-44/sft/checkpoint-46" "${STUB_LOG}" \
  || fail "run 2 passes --resume_from_checkpoint=$TMP/run/seed-44/sft/checkpoint-46 to sft.py"
ok "run 2 resumes Stage 1 from sft/checkpoint-46"
expect_contains "$TWO" "stage 1 learning-rate check: 5.261e-05" "run 2's Stage 1 LR check runs on the resumed log"
expect_contains "$TWO" "starting stage 2 at step 0" "run 2 starts Stage 2 from step 0"
[[ -f "$TMP/run/seed-44/final-merged/config.json" ]] || fail "run 2 wrote final-merged/config.json"
ok "run 2 merges the resumed Stage 1 and finishes Stage 2"

# 5. run 3: nothing left to do
BEFORE="$(wc -l < "${STUB_LOG}")"
PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/run" bash entry/run.sh >"$TMP/three.log" 2>&1 \
  || fail "run 3 exits 0: $(tail -3 "$TMP/three.log")"
THREE="$(cat "$TMP/three.log")"
expect_contains "$THREE" "skipping completed stage 1" "run 3 skips the completed Stage 1"
expect_contains "$THREE" "skipping completed stage 2" "run 3 skips the completed Stage 2"
[[ "$(wc -l < "${STUB_LOG}")" -eq "${BEFORE}" ]] || fail "run 3 called nothing (calls: $(tail -3 "${STUB_LOG}"))"
ok "run 3 skips both completed stages and trains nothing"

# 6. a killed Stage 2 resumes from grpo/checkpoint-20
rm -rf "$TMP/run/seed-44/grpo" "$TMP/run/seed-44/final-merged"
if PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/run" STUB_KILL_GRPO=1 bash entry/run.sh >"$TMP/four.log" 2>&1; then
  fail "the GRPO-killed run exits non-zero"
fi
[[ -f "$TMP/run/seed-44/grpo/checkpoint-20/trainer_state.json" ]] || fail "the GRPO-killed run left grpo/checkpoint-20"
PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/run" bash entry/run.sh >"$TMP/five.log" 2>&1 \
  || fail "the Stage 2 rerun exits 0: $(tail -3 "$TMP/five.log")"
FIVE="$(cat "$TMP/five.log")"
expect_contains "$FIVE" "skipping completed stage 1" "the Stage 2 rerun skips the merged Stage 1"
expect_contains "$FIVE" "resuming stage 2 from $TMP/run/seed-44/grpo/checkpoint-20" "the Stage 2 rerun logs the GRPO resume"
grep -qx "grpo resume=$TMP/run/seed-44/grpo/checkpoint-20" "${STUB_LOG}" \
  || fail "the Stage 2 rerun passes --resume_from_checkpoint=$TMP/run/seed-44/grpo/checkpoint-20"
[[ -f "$TMP/run/seed-44/final-merged/config.json" ]] || fail "the Stage 2 rerun wrote final-merged/config.json"
ok "a killed Stage 2 resumes from grpo/checkpoint-20 and merges"

# 7. the learning-rate guard: a run whose cosine decayed to 0 must fail, not merge a drifted adapter
if PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/decayed" STUB_LR=1.4e-06 bash entry/run.sh >"$TMP/six.log" 2>&1; then
  fail "a decayed learning-rate log fails the run"
fi
grep -q "not the reference 5.261e-05" "$TMP/six.log" || fail "the decayed run names the reference 5.261e-05"
[[ ! -e "$TMP/decayed/seed-44/sft-merged/config.json" ]] || fail "the decayed run merged an adapter"
ok "a log whose learning rate decayed to 0 fails the run before the merge"

# 8. two seeds under one output root must not share a folder, or a rerun would reuse the other seed's model
SEED42="$(SEED=42 HALO_OUT_DIR="$TMP/seeds" bash entry/run.sh --dry-run)"
SEED43="$(SEED=43 HALO_OUT_DIR="$TMP/seeds" bash entry/run.sh --dry-run)"
expect_contains "$SEED42" "$TMP/seeds/seed-42/sft" "a SEED=42 dry run writes under seed-42"
[[ "${SEED42}" != *"seed-43"* ]] || fail "a SEED=42 dry run writes under seed-43"
expect_contains "$SEED43" "$TMP/seeds/seed-43/sft" "a SEED=43 dry run writes under seed-43"
[[ "${SEED43}" != *"seed-42"* ]] || fail "a SEED=43 dry run writes under seed-42"
ok "two seeds under one HALO_OUT_DIR use different folders"

echo "1..$PASS"
