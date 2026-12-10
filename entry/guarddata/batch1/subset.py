"""Pick a small probe subset of the Batch 1 sample.

    python -m guarddata.batch1.subset --n 50 --out data/processed/batch1/probe50.jsonl

Takes every row where the two teachers disagreed with the guide (up to --max-disagree), then fills the rest with agreeing
rows, round-robin over source and teacher1 verdict, so each source and each verdict shows up. Deterministic for a seed.
"""

import argparse
import json
import random
import sys
from pathlib import Path

from guarddata.batch1.report import load, source_of


def pick(rows, t1, t2, n, max_disagree=None, seed=0):
    """Ids of the subset, in sample order. `t1`, `t2`: id -> record with `parsed`."""
    rng = random.Random(seed)
    both = [r for r in rows if r["id"] in t1 and r["id"] in t2]
    differ = [r for r in both if t1[r["id"]]["parsed"]["verdict"] != t2[r["id"]]["parsed"]["verdict"]]
    rng.shuffle(differ)
    chosen = differ[: max_disagree if max_disagree is not None else n]
    chosen = chosen[:n]
    taken = {r["id"] for r in chosen}
    cells = {}
    for r in both:
        if r["id"] not in taken:
            cells.setdefault((source_of(r), t1[r["id"]]["parsed"]["verdict"]), []).append(r)
    order = sorted(cells)
    for k in order:
        rng.shuffle(cells[k])
    while len(chosen) < n and any(cells[k] for k in order):
        for k in order:
            if cells[k] and len(chosen) < n:
                chosen.append(cells[k].pop())
    keep = {r["id"] for r in chosen}
    return [r["id"] for r in rows if r["id"] in keep]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", default="data/processed/batch1/sample.jsonl")
    ap.add_argument("--dir", default="data/processed/batch1")
    ap.add_argument("--variant", default="guide")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--max-disagree", type=int, default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    rows = [json.loads(x) for x in Path(args.sample).read_text().splitlines() if x.strip()]
    t1 = load(Path(args.dir) / f"teacher1-{args.variant}.jsonl")
    t2 = load(Path(args.dir) / f"teacher2-{args.variant}.jsonl")
    ids = set(pick(rows, t1, t2, args.n, args.max_disagree, args.seed))
    sub = [r for r in rows if r["id"] in ids]
    Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sub))
    print(f"wrote {len(sub)} rows to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
