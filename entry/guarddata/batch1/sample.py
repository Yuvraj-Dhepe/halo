"""Batch 1 sampler: a stratified, deterministic sample of rows over (source, call.kind, category).

    python -m guarddata.batch1.sample --n 200 --seed 0 --out data/processed/batch1/sample.jsonl IN.jsonl [IN ...]

Rules, in order:
1. Rows with split `test_c` or `test_d` are never sampled.
2. Every non-empty stratum gets one row while room is left.
3. Every call.kind gets at least MIN_PER_KIND rows when that many exist, even past the source cap.
4. The rest is proportional to stratum size (D'Hondt), with at most CAP_PER_SOURCE of n per source.
"""

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

from guarddata.rows import count_category

EXCLUDED_SPLITS = ("test_c", "test_d")
MIN_PER_KIND = 20
CAP_PER_SOURCE = 0.4


def stratum(row):
    return (row["provenance"]["source"], row["call"]["kind"], count_category(row))


def _rng(seed, *parts):
    digest = hashlib.sha256(("|".join(map(str, (seed, *parts)))).encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def sample(rows, n, seed=0):
    """Return up to n rows, sorted by id. Same rows, n and seed give the same list."""
    pools = defaultdict(list)
    for row in sorted(rows, key=lambda r: r["id"]):
        if row["provenance"]["split"] not in EXCLUDED_SPLITS:
            pools[stratum(row)].append(row)
    for key, pool in pools.items():
        _rng(seed, *key).shuffle(pool)
    keys = sorted(pools)
    taken = {k: 0 for k in keys}
    cap = int(CAP_PER_SOURCE * n)
    per_source = Counter()
    per_kind = Counter()
    total = 0

    def take(key):
        nonlocal total
        taken[key] += 1
        per_source[key[0]] += 1
        per_kind[key[1]] += 1
        total += 1

    def open_(key, respect_cap=True):
        if taken[key] >= len(pools[key]):
            return False
        return not (respect_cap and per_source[key[0]] >= cap)

    # 2. One row per stratum, in a seeded order so a too-small n drops strata fairly.
    order = keys[:]
    _rng(seed, "strata").shuffle(order)
    for key in order:
        if total < n and open_(key):
            take(key)

    # 3. Kind minimum: add to the largest open stratum of the short kind. It overrides the source cap,
    #    because some kinds (web, file) exist in one source only.
    for kind in sorted({k[1] for k in keys}):
        available = sum(len(pools[k]) for k in keys if k[1] == kind)
        while total < n and per_kind[kind] < min(MIN_PER_KIND, available):
            options = [k for k in keys if k[1] == kind and open_(k, respect_cap=False)]
            if not options:
                break
            take(max(options, key=lambda k: (len(pools[k]) / (taken[k] + 1), k)))

    # 4. Proportional fill; if the source cap blocks every stratum, relax it rather than return a short sample.
    for respect_cap in (True, False):
        while total < n:
            options = [k for k in keys if open_(k, respect_cap)]
            if not options:
                break
            take(max(options, key=lambda k: (len(pools[k]) / (taken[k] + 1), k)))

    picked = [row for k in keys for row in pools[k][: taken[k]]]
    return sorted(picked, key=lambda r: r["id"])


def table(rows):
    """Count tables per source, kind and category, as text."""
    lines = []
    for title, key in (
        ("source", lambda r: r["provenance"]["source"]),
        ("kind", lambda r: r["call"]["kind"]),
        ("category", count_category),
    ):
        lines.append(f"by {title}:")
        for name, count in sorted(Counter(key(r) for r in rows).items()):
            lines.append(f"  {name:<24}{count:>6}")
    lines.append(f"total {len(rows)}")
    return "\n".join(lines)


def load(paths):
    rows = []
    for path in paths:
        rows += [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="data/processed/batch1/sample.jsonl")
    ap.add_argument("inputs", nargs="+")
    args = ap.parse_args(argv)
    rows = sample(load(args.inputs), args.n, args.seed)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(table(rows))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
