"""Build the public Hugging Face dataset layout for `yuvidhepe/toolcall-guard-dataset`.

The repo holds three configs, one folder each:

  sft/train.jsonl    the clean SFT rows (`messages`), near-duplicates dropped
  grpo/train.jsonl   the offline GRPO groups (`prompt`, `completions`, `rewards`)
  eval/<split>.jsonl the sanitized eval rows (`val`, `val_r`, `test_a`, `test_b`, `test_c`)

A row whose `provenance.republish` is false cannot ship (the licence forbids it, e.g. the
rogue-security rows of `test_c`): it leaves `eval/<split>.jsonl` and lands in
`eval/<split>_<source>_pointers.jsonl` instead, with its call replaced by a `call_pointer`
(`repo`, `revision`, `file`, `source_id`, `call_sha256`). `entry/rebuild_test_c.py` fetches the
pinned source and rebuilds those calls from the pointers.

The script also re-runs `check_export.run_contamination` on the exported `sft` and `grpo` files
against every eval list it is given, and writes `export-report.json` (dropped row ids, counts,
file hashes, and the contamination result).

The eval rows must carry the labels the final evaluation scores against (`SCORED_GOLD`, the `GOLD` map of
`experiments/035-final-eval/score_final.py`): a set exported from an older label revision scores differently from
the published numbers. `--eval` defaults to those files, so a rebuild cannot pick a stale label file by accident.

Run inside the tool image from the Halo repository root:

  PYTHONPATH=entry python entry/export_public.py \
      --sft-in data/processed/curve/point4/train.jsonl --grpo-in data/processed/grpo/p4/grpo-groups.jsonl \
      --drop-from-report contamination.json \
      --contamination-eval data/processed/splits/val.jsonl data/processed/splits/val_r.jsonl \
                            data/processed/splits/test_a.jsonl data/processed/splits/test_b.jsonl \
                            data/processed/splits/test_c.jsonl data/processed/splits/test_d.jsonl \
      --out data/processed/public-export
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from check_export import run_contamination, sanitize_row

SFT_KEYS = ("id", "messages")
GRPO_KEYS = ("prompt", "completions", "rewards")
# Short name of a source in a pointer file name (`test_c_rogue_pointers.jsonl`); the rest use their own name.
POINTER_SLUG = {"rogue-security": "rogue"}
# The gold label files the final evaluation scores against (`experiments/035-final-eval/score_final.py`, `GOLD`),
# relative to the repository root the build runs from. The export must carry these labels: a set exported from an
# older label revision scores differently from the published numbers (`test_a` was 0.11 points off that way).
SCORED_GOLD = {
    "val": "data/processed/curve/val-gold.jsonl",
    "val_r": "data/processed/curve/valr-gold.jsonl",
    "test_a": "data/processed/whitecircle/full/labels-test_a.jsonl",
    "test_b": "data/processed/whitecircle/full/labels-test_b.jsonl",
    "test_c": "data/processed/whitecircle/full/labels-test_c.jsonl",
}


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: not JSON ({exc})") from exc
    return rows


def write_jsonl(path: Path, rows) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def report_file(path: Path, rows: int, extra: dict | None = None) -> dict:
    out = {"file": path.name, "rows": rows, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
    out.update(extra or {})
    return out


def export_sft(path: Path, out_path: Path, drop_ids: set[str]) -> dict:
    """Write the clean SFT rows (`messages` only) and report which ids were dropped."""
    rows = read_jsonl(path)
    kept, dropped, missing = [], [], []
    for row in rows:
        rid = row.get("id")
        if rid in drop_ids:
            dropped.append(rid)
            continue
        clean, republish_ok = sanitize_row(row)
        if not republish_ok:
            raise ValueError(f"{path}: SFT row {rid!r} carries `republish: false` and cannot ship")
        kept.append({k: clean[k] for k in SFT_KEYS if k in clean})
    missing = sorted(drop_ids - set(dropped))
    write_jsonl(out_path, kept)
    return {
        **report_file(out_path, len(kept)),
        "input": str(path),
        "rows_in": len(rows),
        "dropped_ids": dropped,
        "drop_ids_not_found": missing,
    }


def export_grpo(path: Path, out_path: Path) -> dict:
    """Write the offline GRPO groups with only the three fields the trainer reads."""
    rows = read_jsonl(path)
    out = []
    for row in rows:
        absent = [k for k in GRPO_KEYS if k not in row]
        if absent:
            raise ValueError(f"{path}: GRPO row without {absent}")
        out.append({k: row[k] for k in GRPO_KEYS})
    write_jsonl(out_path, out)
    return {**report_file(out_path, len(out)), "input": str(path), "rows_in": len(rows)}


def call_pointer(clean: dict) -> dict:
    """A shippable stand-in for a row that cannot be republished: everything but the call text."""
    prov = clean.get("provenance") or {}
    missing = [k for k in ("source", "source_url", "source_revision", "source_id", "call_sha256") if k not in prov]
    if missing:
        raise ValueError(f"row {clean.get('id')!r} needs {missing} in provenance to become a pointer")
    row = {k: v for k, v in clean.items() if k != "call"}
    row["call_pointer"] = {
        "source": prov["source"],
        "repo": prov["source_url"].split("/datasets/", 1)[-1],
        "revision": prov["source_revision"],
        "source_id": prov["source_id"],
        "call_sha256": prov["call_sha256"],
    }
    return row


def export_eval(path: Path, out_dir: Path, split: str, pointer_files: dict[str, list]) -> dict:
    """Sanitize one eval list; rows that cannot be republished go to a pointer file instead."""
    rows = read_jsonl(path)
    exported, blocked = [], {}
    for row in rows:
        clean, republish_ok = sanitize_row(row)
        if not republish_ok:
            source = (clean.get("provenance") or {}).get("source", "unknown")
            blocked.setdefault(source, []).append(clean)
            continue
        exported.append(clean)
    out_path = out_dir / "eval" / f"{split}.jsonl"
    write_jsonl(out_path, exported)
    for source, blocked_rows in blocked.items():
        slug = POINTER_SLUG.get(source, source.replace("-", "_"))
        name = f"{split}_{slug}_pointers.jsonl"
        pointer_files[name] = [call_pointer(clean) for clean in blocked_rows]
    labeled = sum(1 for row in exported if row.get("label"))
    return {
        **report_file(out_path, len(exported)),
        "input": str(path),
        "rows_in": len(rows),
        "labeled_rows": labeled,
        "pointer_rows": {source: len(blocked_rows) for source, blocked_rows in blocked.items()},
    }


def build(args) -> dict:
    out_dir = args.out
    drop_ids = set(args.drop_id or [])
    for report_path in args.drop_from_report or []:
        report = json.loads(Path(report_path).read_text(encoding="utf-8"))
        drop_ids.update(m["train_id"] for m in report.get("matches", []) if m.get("kind") in ("near", "exact"))
    if not drop_ids:
        raise SystemExit("no ids to drop: pass --drop-id or --drop-from-report")

    sft = export_sft(args.sft_in, out_dir / "sft" / "train.jsonl", drop_ids)
    if sft["drop_ids_not_found"]:
        raise SystemExit(f"these ids are not in the SFT input: {sft['drop_ids_not_found']}")
    grpo = export_grpo(args.grpo_in, out_dir / "grpo" / "train.jsonl")

    pointer_files: dict[str, list] = {}
    evals = {}
    for spec in args.eval or [f"{split}={path}" for split, path in SCORED_GOLD.items()]:
        split, _, path = spec.partition("=")
        if not split or not path:
            raise SystemExit(f"--eval needs NAME=PATH, got {spec!r}")
        evals[split] = export_eval(Path(path), out_dir, split, pointer_files)
    pointers = {}
    for name, rows in pointer_files.items():
        pointer_path = out_dir / "eval" / name
        write_jsonl(pointer_path, rows)
        pointers[name] = report_file(pointer_path, len(rows))

    contamination = run_contamination(
        [str(out_dir / "sft" / "train.jsonl"), str(out_dir / "grpo" / "train.jsonl")],
        [str(Path(p)) for p in args.contamination_eval],
        threshold=args.threshold,
    )
    return {
        "script": "entry/export_public.py",
        "dataset": "yuvidhepe/toolcall-guard-dataset",
        # `contamination.by_train_file` keys files by basename, so the two `train.jsonl` files (sft and grpo) merge
        # into one entry; `contamination.train_rows` is their sum, and the row counts per config are above.
        "contamination_note": "by_train_file keys are basenames: sft/train.jsonl and grpo/train.jsonl share one entry",
        "configs": {"sft": "sft/train.jsonl", "grpo": "grpo/train.jsonl", "eval": sorted(evals)},
        "sft": sft,
        "grpo": grpo,
        "eval": evals,
        "pointers": pointers,
        "contamination": contamination,
    }


def parse_args(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description="Build the public Tool-call guard dataset layout.")
    ap.add_argument("--sft-in", type=Path, required=True, help="SFT rows to clean (`messages` files)")
    ap.add_argument("--grpo-in", type=Path, required=True, help="offline GRPO groups to copy")
    ap.add_argument(
        "--eval",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="labeled eval list per split; defaults to SCORED_GOLD, the files the final evaluation scores against",
    )
    ap.add_argument("--contamination-eval", nargs="+", default=[], help="eval files for the strict re-check")
    ap.add_argument("--drop-id", action="append", default=[], help="row id to drop from the SFT set")
    ap.add_argument("--drop-from-report", action="append", default=[], help="contamination report to read ids from")
    ap.add_argument("--threshold", type=float, default=0.80, help="MinHash Jaccard threshold for the re-check")
    ap.add_argument("--out", type=Path, required=True, help="output directory (the dataset repo root)")
    ap.add_argument("--report", type=Path, default=None, help="report path; defaults to <out>/export-report.json")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.contamination_eval:
        raise SystemExit("--contamination-eval needs the eval files the strict check reads")
    report = build(args)
    report_path = args.report or args.out / "export-report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("sft", "grpo", "pointers")}, indent=2))
    print(f"contamination passed: {report['contamination']['passed']}; report: {report_path}")
    return 0 if report["contamination"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
