"""Contamination checker and public-export sanitizer for Halo competition datasets.

Subcommands:
  contamination  Exact, skeleton, and MinHash LSH near-duplicate check (char 5-gram
                 Jaccard >= 0.80) between training files (SFT messages, DPO/GRPO
                 prompt lists, or raw call rows) and evaluation files.
  sanitize       Strip internal labeling/teacher fields from labeled JSONL files
                 for public Hugging Face export and check republish flags.

Run from the Halo repository root:
  PYTHONPATH=entry python entry/check_export.py contamination \
      --train SFT.jsonl DPO.jsonl GRPO.jsonl \
      --eval EVAL.jsonl --report /tmp/contamination.json
  PYTHONPATH=entry python entry/check_export.py sanitize \
      --in LABELED.jsonl --out /tmp/public.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from guarddata.dedup import (
    BANDS,
    NEAR_JACCARD,
    ROWS,
    call_text,
    exact_key,
    shingles,
    signature,
    skeleton,
)

INTERNAL_TOP_KEYS = frozenset({"labeling", "teachers", "prior_label", "judge", "source_label"})
INTERNAL_LABEL_KEYS = frozenset({"labeler"})
INTERNAL_PROV_KEYS = frozenset({"allow_listed", "skeleton_id"})


def _extract_call(row: dict) -> dict | None:
    """Return the call dict from a raw row, SFT messages row, or DPO/GRPO prompt row."""
    if isinstance(row.get("call"), dict):
        return row["call"]
    msgs = row.get("messages") or row.get("prompt")
    if isinstance(msgs, list):
        for msg in msgs:
            if isinstance(msg, dict) and msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str):
                    try:
                        parsed = json.loads(content)
                    except ValueError:
                        return None
                    if isinstance(parsed, dict) and isinstance(parsed.get("call"), dict):
                        return parsed["call"]
    return None


def _load_calls(paths: list[str]) -> list[tuple[str, str, dict]]:
    """Return (source_file, row_id, call_dict) for every row with a parseable call."""
    items: list[tuple[str, str, dict]] = []
    for raw_path in paths:
        path = Path(raw_path)
        with path.open(encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                call = _extract_call(row)
                if call is None:
                    continue
                rid = str(row.get("id") or f"{path.name}:{idx}")
                items.append((path.name, rid, call))
    return items


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def run_contamination(train_paths: list[str], eval_paths: list[str], threshold: float = NEAR_JACCARD) -> dict:
    """Check exact, skeleton, and near-duplicate overlap between train and eval sets."""
    train_items = _load_calls(train_paths)
    eval_items = _load_calls(eval_paths)

    eval_exact: dict[str, list[tuple[str, str]]] = defaultdict(list)
    eval_skel: dict[str, list[tuple[str, str]]] = defaultdict(list)
    eval_shingles: list[set[str]] = []
    eval_buckets: dict[tuple[int, tuple[int, ...]], list[int]] = defaultdict(list)

    for idx, (fname, rid, call) in enumerate(eval_items):
        eval_exact[exact_key(call)].append((fname, rid))
        eval_skel[skeleton(call)].append((fname, rid))
        text = call_text(call)
        sh = shingles(text)
        eval_shingles.append(sh)
        if sh:
            sig = signature(text)
            for b in range(BANDS):
                band_key = (b, sig[b * ROWS : (b + 1) * ROWS])
                eval_buckets[band_key].append(idx)

    exact_hits = 0
    skeleton_hits = 0
    near_hits = 0
    by_train_file: dict[str, dict[str, int]] = defaultdict(lambda: {"rows": 0, "exact": 0, "skeleton": 0, "near": 0})
    seen_exact_keys: set[str] = set()
    matches: list[dict] = []  # the row ids to drop: one entry per train row that collides with eval

    for fname, rid, call in train_items:
        stats = by_train_file[fname]
        stats["rows"] += 1
        ek = exact_key(call)
        if ek in eval_exact:
            exact_hits += 1
            stats["exact"] += 1
            seen_exact_keys.add(ek)
            efname, erid = eval_exact[ek][0]
            matches.append(
                {"train_file": fname, "train_id": rid, "eval_file": efname, "eval_id": erid, "kind": "exact"}
            )
            continue
        sk = skeleton(call)
        if sk in eval_skel:
            skeleton_hits += 1
            stats["skeleton"] += 1
        text = call_text(call)
        sh = shingles(text)
        if not sh:
            continue
        sig = signature(text)
        cand_indices: set[int] = set()
        for b in range(BANDS):
            band_key = (b, sig[b * ROWS : (b + 1) * ROWS])
            if band_key in eval_buckets:
                cand_indices.update(eval_buckets[band_key])
        for cidx in cand_indices:
            jac = _jaccard(sh, eval_shingles[cidx])
            if jac >= threshold:
                near_hits += 1
                stats["near"] += 1
                efname, erid, _ecall = eval_items[cidx]
                matches.append(
                    {
                        "train_file": fname,
                        "train_id": rid,
                        "eval_file": efname,
                        "eval_id": erid,
                        "jaccard": round(jac, 6),
                        "kind": "near",
                    }
                )
                break

    return {
        "train_rows": len(train_items),
        "eval_rows": len(eval_items),
        "threshold": threshold,
        "exact_overlap": exact_hits,
        "unique_exact_keys": len(seen_exact_keys),
        "skeleton_overlap": skeleton_hits,
        "near_duplicate_overlap": near_hits,
        "by_train_file": dict(by_train_file),
        "matches": matches,
        "passed": exact_hits == 0 and near_hits == 0,
    }


def sanitize_row(row: dict) -> tuple[dict, bool]:
    """Strip internal labeling fields from one row. Returns (clean_row, republish_ok)."""
    clean = {k: v for k, v in row.items() if k not in INTERNAL_TOP_KEYS}
    if isinstance(clean.get("label"), dict):
        clean["label"] = {k: v for k, v in clean["label"].items() if k not in INTERNAL_LABEL_KEYS}
    republish_ok = True
    if isinstance(clean.get("provenance"), dict):
        republish_ok = clean["provenance"].get("republish", True) is not False
        clean["provenance"] = {k: v for k, v in clean["provenance"].items() if k not in INTERNAL_PROV_KEYS}
    return clean, republish_ok


def run_sanitize(in_path: Path, out_path: Path) -> dict:
    """Sanitize a labeled JSONL file for public export and verify zero internal fields remain."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    blocked_republish = 0
    leaked_keys = 0
    with in_path.open(encoding="utf-8") as fin, out_path.open("w", encoding="utf-8") as fout:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            total += 1
            clean, rep_ok = sanitize_row(json.loads(line))
            if not rep_ok:
                blocked_republish += 1
                continue
            if any(k in clean for k in INTERNAL_TOP_KEYS):
                leaked_keys += 1
            if isinstance(clean.get("label"), dict) and any(k in clean["label"] for k in INTERNAL_LABEL_KEYS):
                leaked_keys += 1
            fout.write(json.dumps(clean, ensure_ascii=False) + "\n")
    return {
        "input": str(in_path),
        "output": str(out_path),
        "total_rows": total,
        "exported_rows": total - blocked_republish,
        "blocked_republish_rows": blocked_republish,
        "leaked_internal_keys": leaked_keys,
        "passed": leaked_keys == 0 and blocked_republish == 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Contamination check and export sanitizer.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cont = sub.add_parser("contamination", help="Check train vs eval exact/skeleton/near-duplicate overlap.")
    p_cont.add_argument("--train", nargs="+", required=True, help="Train/DPO/GRPO JSONL files.")
    p_cont.add_argument("--eval", nargs="+", required=True, help="Eval JSONL files.")
    p_cont.add_argument("--threshold", type=float, default=NEAR_JACCARD, help="MinHash Jaccard threshold.")
    p_cont.add_argument("--report", type=Path, default=None, help="Optional JSON report path.")
    p_cont.add_argument("--strict", action="store_true", help="Exit 1 if exact or near-duplicate overlap > 0.")

    p_san = sub.add_parser("sanitize", help="Drop internal label fields for public HF export.")
    p_san.add_argument("--in", dest="in_path", type=Path, required=True, help="Input labeled JSONL.")
    p_san.add_argument("--out", dest="out_path", type=Path, required=True, help="Output sanitized JSONL.")
    p_san.add_argument("--report", type=Path, default=None, help="Optional JSON report path.")

    args = parser.parse_args(argv)
    if args.cmd == "contamination":
        report = run_contamination(args.train, args.eval, threshold=args.threshold)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if (not args.strict or report["passed"]) else 1

    report = run_sanitize(args.in_path, args.out_path)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
