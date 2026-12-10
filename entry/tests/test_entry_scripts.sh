#!/usr/bin/env bash
# The entry scripts keep the shape the competition needs.
#  1. both scripts parse
#  2. entry/run.sh --dry-run renders the two stage configs and resolves each adapter folder
#  3. resolve_adapter_dir answers the run folder, else the newest checkpoint that holds an adapter
#  4. entry/eval.sh refuses a base+tuned pair on one --server-url and --skip-base with no --tuned
#  5. a mock entry/eval.sh run (fake `python`) writes a summary through the val + val-R path and the single-model path
#  6. --model scores the one model it names under the tag `model`, and refuses the two-model flags
#  7. the interpreter rule: a lone `python3` on PATH is enough, and offline mode without one that has vllm exits 2
#
# No GPU, no vLLM, no network. Run from the Halo repository root: bash entry/tests/test_entry_scripts.sh
set -euo pipefail

cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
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
bash -n entry/eval.sh || fail "entry/eval.sh parses"
ok "entry/run.sh and entry/eval.sh parse"

# 2. the dry run
DRY="$(HALO_OUT_DIR="$TMP/dry" bash entry/run.sh --dry-run)"
expect_contains "$DRY" "yuvidhepe/toolcall-guard-dataset:sft" "run.sh --dry-run renders the SFT Hub config"
expect_contains "$DRY" "lfm3-grpo-lora.yaml" "run.sh --dry-run renders the GRPO config"
expect_contains "$DRY" "scripts/training/sft.py" "run.sh --dry-run runs stage 1"
expect_contains "$DRY" 'resolve_adapter_dir' "run.sh --dry-run resolves the stage 1 adapter"
expect_contains "$DRY" "final-merged" "run.sh --dry-run merges the final adapter"
[[ -z "$(ls -A "$TMP/dry" 2>/dev/null || true)" ]] || fail "run.sh --dry-run writes nothing"
ok "run.sh --dry-run writes nothing"

# 3. resolve_adapter_dir, lifted out of run.sh so the helper is tested on its own
eval "$(sed -n '/^resolve_adapter_dir()/,/^}/p' entry/run.sh)"
mkdir -p "$TMP/run/sft/checkpoint-400" "$TMP/run/sft/checkpoint-465" "$TMP/run/empty"
touch "$TMP/run/sft/checkpoint-465/adapter_config.json"
[[ "$(resolve_adapter_dir "$TMP/run/sft")" == "$TMP/run/sft/checkpoint-465" ]] \
  || fail "resolve_adapter_dir finds the newest checkpoint adapter"
ok "resolve_adapter_dir finds the newest checkpoint adapter"
touch "$TMP/run/sft/adapter_config.json"
[[ "$(resolve_adapter_dir "$TMP/run/sft")" == "$TMP/run/sft" ]] || fail "resolve_adapter_dir prefers the run's own adapter"
ok "resolve_adapter_dir prefers the run's own adapter"
if resolve_adapter_dir "$TMP/run/empty" >/dev/null; then fail "resolve_adapter_dir fails on a folder without an adapter"; fi
ok "resolve_adapter_dir fails on a folder without an adapter"

# 4. eval.sh argument checks
out="$(bash entry/eval.sh --tuned M --server-url http://127.0.0.1:9 --eval-data d.jsonl 2>&1 || true)"
expect_contains "$out" "serves one model" "eval.sh refuses base and tuned on one --server-url"
out="$(bash entry/eval.sh --skip-base --eval-data d.jsonl 2>&1 || true)"
expect_contains "$out" "nothing to score" "eval.sh refuses --skip-base without --tuned"
out="$(bash entry/eval.sh --help 2>&1 || true)"
expect_contains "$out" "toolcall-guard-dataset:eval" "eval.sh --help names the default Hub eval data"

# 5. a mock run: a `python` on PATH that answers the three calls eval.sh makes
REAL_PY="$(command -v python3 || command -v python)" || fail "an interpreter to write the mock against"
write_mock() { # target
  {
    printf '#!%s\n' "$REAL_PY"
    cat <<'PY'
"""Stand-in for an interpreter in the eval.sh mock: fakes eval_vllm.py and `-m guarddata.evalcmd`, runs the rest."""
import json
import os
import sys
from pathlib import Path

log = os.environ.get("MOCK_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(" ".join(sys.argv[1:]) + "\n")

argv = sys.argv[1:]
if argv and argv[0].endswith("eval_vllm.py"):
    def value(flag, default=None):
        return argv[argv.index(flag) + 1] if flag in argv else default
    out = Path(value("--out") or value("--materialize"))
    if "--materialize" in argv:
        limit = int(value("--max-rows") or 2)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps({"id": f"mock:{i}", "label": {"verdict": "allow",
                          "category": "none", "evidence": ""}}) + "\n" for i in range(limit)))
        print(f"materialized {limit} rows to {out}")
    else:
        labels = [json.loads(line) for line in Path(value("--eval-data")).read_text().splitlines() if line]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps({"id": r["id"], "raw": "\\boxed{allow/none}"}) + "\n" for r in labels))
        print(f"wrote {len(labels)} rows to {out}")
    raise SystemExit(0)
if "-m" in argv and "guarddata.evalcmd" in argv:
    out = argv[argv.index("--out") + 1]
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    if "dev" in argv:
        body = {"new": {"val": {"err": 10.0}, "val_r": {"err": 12.0}, "err_dev": {"err": 10.6}}}
    else:
        body = {"metrics": {"cost_weighted_error": 10.0, "macro_f1": 0.9, "parse_rate": 1.0}}
    Path(out).write_text(json.dumps(body))
    raise SystemExit(0)
if "-" in argv:  # the summary heredoc: run it for real with its arguments
    dash = argv.index("-")
    if dash == 0:
        args, script = argv[1:], sys.stdin.read()
    else:
        args, script = argv[dash + 1 :], sys.stdin.read()
    sys.argv = ["-"] + args
    exec(compile(script, "<stdin>", "exec"), {"__name__": "__main__"})
    raise SystemExit(0)
print(f"mock interpreter: unexpected call {argv}", file=sys.stderr)
raise SystemExit(3)
PY
  } >"$1"
  chmod +x "$1"
}

mkdir -p "$TMP/bin" "$TMP/bin3" "$TMP/data"
write_mock "$TMP/bin/python"
write_mock "$TMP/bin3/python3"
printf '{"id": "mock:0"}\n{"id": "mock:1"}\n' >"$TMP/data/val.jsonl"
printf '{"id": "mock:0"}\n{"id": "mock:1"}\n' >"$TMP/data/valr.jsonl"

# Offline mode wants an interpreter that imports vllm, and the mock cannot: name it with PYTHON, as a user would.
PYTHON="$TMP/bin/python" PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/eval-two" \
  bash entry/eval.sh --tuned MockModel --offline-vllm --seeds "0" \
  --eval-data "$TMP/data/val.jsonl" --eval-split val --valr-data "$TMP/data/valr.jsonl" --valr-split val_r \
  >"$TMP/two.log" 2>&1 || fail "eval.sh two-model --offline-vllm run exits 0: $(tail -3 "$TMP/two.log")"
[[ -s "$TMP/eval-two/summary.json" ]] || fail "eval.sh writes summary.json"
grep -q '"tuned"' "$TMP/eval-two/summary.json" || fail "the summary holds the tuned model"
grep -q '"base"' "$TMP/eval-two/summary.json" || fail "the summary holds the base model"
[[ -s "$TMP/eval-two/tuned/seed-0/dev-metrics.json" ]] || fail "the dev score runs with --valr-data"
ok "eval.sh two-model --offline-vllm run scores val + val-R and writes the summary"

PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/eval-one" \
  bash entry/eval.sh --tuned MockModel --skip-base --server-url http://127.0.0.1:9/v1 --seeds "0" \
  --max-rows 1 --eval-data "$TMP/data/val.jsonl" --eval-split val \
  >"$TMP/one.log" 2>&1 || fail "eval.sh single-model --server-url run exits 0: $(tail -3 "$TMP/one.log")"
grep -q '"tuned"' "$TMP/eval-one/summary.json" || fail "the single-model summary holds the tuned model"
if grep -q '"base"' "$TMP/eval-one/summary.json"; then fail "--skip-base left the base model out of the summary"; fi
ok "eval.sh single-model --server-url run with --skip-base scores the tuned model alone"

# 6. --model: one model, tag `model`, no base model
PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/eval-model" \
  bash entry/eval.sh --model MockModel --server-url http://127.0.0.1:9/v1 --seeds "0" \
  --max-rows 1 --eval-data "$TMP/data/val.jsonl" --eval-split val \
  --valr-data "$TMP/data/valr.jsonl" --valr-split val_r \
  >"$TMP/model.log" 2>&1 || fail "eval.sh --model run exits 0: $(tail -3 "$TMP/model.log")"
grep -q '"model"' "$TMP/eval-model/summary.json" || fail "the --model summary holds the key model"
[[ -s "$TMP/eval-model/model/seed-0/val-metrics.json" ]] || fail "the --model run writes under model/seed-0"
[[ -s "$TMP/eval-model/model/seed-0/dev-metrics.json" ]] || fail "the --model run keeps the dev score"
if grep -q '"base"\|"tuned"' "$TMP/eval-model/summary.json"; then fail "--model left the base and tuned tags out"; fi
ok "eval.sh --model scores the one model it names under the tag model"

set +e
out="$(bash entry/eval.sh --model M --tuned T --eval-data d.jsonl 2>&1)"
rc=$?
set -e
expect_contains "$out" "cannot be combined" "eval.sh refuses --model next to --tuned"
[[ $rc -eq 2 ]] || fail "eval.sh --model with --tuned exits 2 (got $rc)"

# 7. the interpreter rule: only a `python3` on a minimal PATH, and no interpreter with vllm in offline mode
MOCK_LOG="$TMP/py3-calls.log" PATH="$TMP/bin3:/usr/bin:/bin" HALO_OUT_DIR="$TMP/eval-py3" \
  env -u PYTHON -u VLLM_SERVER_URL \
  bash entry/eval.sh --model MockModel --server-url http://127.0.0.1:9/v1 --seeds "0" --max-rows 1 \
  --eval-data "$TMP/data/val.jsonl" --eval-split val \
  >"$TMP/py3.log.out" 2>&1 || fail "eval.sh runs with only python3 on PATH: $(tail -3 "$TMP/py3.log.out")"
[[ -s "$TMP/py3-calls.log" ]] || fail "the python3 on PATH is the interpreter eval.sh runs"
[[ -s "$TMP/eval-py3/summary.json" ]] || fail "the python3 run writes summary.json"
ok "eval.sh runs with only python3 on a minimal PATH"

# 8. an address in the environment replaces the one in the command
MOCK_LOG="$TMP/env-calls.log" PATH="$TMP/bin:$PATH" HALO_OUT_DIR="$TMP/eval-env" \
  VLLM_SERVER_URL="http://vllm.internal:8000/v1" \
  bash entry/eval.sh --model MockModel --server-url http://127.0.0.1:9/v1 --seeds "0" --max-rows 1 \
  --eval-data "$TMP/data/val.jsonl" --eval-split val \
  >"$TMP/env.log.out" 2>&1 || fail "eval.sh runs with VLLM_SERVER_URL set: $(tail -3 "$TMP/env.log.out")"
grep -q -- "--server-url http://vllm.internal:8000/v1" "$TMP/env-calls.log" \
  || fail "the prediction call gets the address of VLLM_SERVER_URL"
if grep -q -- "--server-url http://127.0.0.1:9/v1" "$TMP/env-calls.log"; then
  fail "the address of the command is not used when VLLM_SERVER_URL is set"
fi
expect_contains "$(cat "$TMP/env.log.out")" "VLLM_SERVER_URL is set" "eval.sh says that VLLM_SERVER_URL replaces --server-url"

set +e
out="$(PATH="$TMP/bin3:/usr/bin:/bin" env -u PYTHON -u VLLM_SERVER_URL \
  bash entry/eval.sh --tuned M --offline-vllm --seeds "0" --eval-data "$TMP/data/val.jsonl" 2>&1)"
rc=$?
set -e
expect_contains "$out" "pinned vLLM image" "eval.sh offline mode says which image to run in"
[[ $rc -eq 2 ]] || fail "eval.sh offline mode with no vllm anywhere exits 2 (got $rc)"

echo "1..$PASS"
