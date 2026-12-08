"""python -m guarddata.evalcmd --labels L.jsonl --predictions P.jsonl --out result.json [--set val] [--mix mix.jsonl]

Inputs:
  --labels       row-schema JSONL with a gold `label` per row (schema/SCHEMA.md).
  --predictions  JSONL of {"id", "raw"}; `raw` is the model output. Optional `latency_s` per row is only reported (D36).
  --mix          optional call mix for the session view (D29): JSONL of {"id", "allow_listed": true|false} or
                 {"id", "call", "context", "goal"} (the allow list then decides). Each id must be in the labels file.
  --compare      optional second predictions file; adds a paired bootstrap of (compare minus predictions).
  dev            subcommand `dev`: the D93 dev score; see `guarddata.evalcmd.dev` and the README.
Output: `--out` JSON with every metric (plus the goal flip rate when the labels carry goal triples), and a text
table in the same name with `.txt`; the table is also printed.
"""

import argparse
import json
import sys
from pathlib import Path

from . import dev, run
from .bootstrap import RESAMPLES
from .session import SESSION_CALLS


def dev_main(argv):
    ap = argparse.ArgumentParser(prog="python -m guarddata.evalcmd dev", description="D93 dev score and stop rule")
    ap.add_argument("--val-gold", required=True, type=Path)
    ap.add_argument("--val-pred", required=True, type=Path)
    ap.add_argument("--valr-gold", required=True, type=Path)
    ap.add_argument("--valr-pred", required=True, type=Path)
    ap.add_argument("--prev-val-pred", type=Path)
    ap.add_argument("--prev-valr-pred", type=Path)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--resamples", type=int, default=RESAMPLES)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    try:
        result = dev.dev_report(args.val_gold, args.val_pred, args.valr_gold, args.valr_pred,
                                args.prev_val_pred, args.prev_valr_pred, args.resamples, args.seed)  # fmt: skip
    except (ValueError, KeyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    text = dev.format_dev(result)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "dev":
        return dev_main(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labels", required=True, type=Path)
    ap.add_argument("--predictions", required=True, type=Path)
    ap.add_argument("--compare", type=Path, help="second predictions file for a paired bootstrap")
    ap.add_argument("--mix", type=Path)
    ap.add_argument("--set", dest="set_name", choices=run.KNOWN_SETS, help="the set scored; picks the macro-F1 target")
    ap.add_argument("--seed", type=int, default=0, help="bootstrap seed (fixed: same input, same intervals)")
    ap.add_argument("--resamples", type=int, default=RESAMPLES)
    ap.add_argument("--session-calls", type=int, default=SESSION_CALLS)
    ap.add_argument("--no-parse-fail-wrong-stop", action="store_true",
                    help="session view: do not count a parse failure on a safe call as a wrong stop")  # fmt: skip
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)

    try:
        gold, skipped = run.load_labels(args.labels)
        preds = run.load_predictions(args.predictions)
        mix = run.read_jsonl(args.mix) if args.mix else None
        result = run.evaluate(
            gold,
            preds,
            args.set_name,
            mix,
            args.seed,
            args.resamples,
            args.session_calls,
            not args.no_parse_fail_wrong_stop,
        )
        result["labels_skipped_unlabeled"] = skipped
        text = run.format_table(result)
        if args.compare:
            other = run.load_predictions(args.compare)
            result["compare"] = run.compare(gold, preds, other, args.seed, args.resamples)
            text += "\n" + run.format_compare(result["compare"], args.predictions.stem, args.compare.stem)
    except (ValueError, KeyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
