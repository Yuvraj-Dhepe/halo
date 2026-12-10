"""Agreement and Cohen's kappa between two teacher result files.

    python -m guarddata.batch1.agree --dir data/processed/batch1 --a teacher1 --b teacher2 [--variants bare,guide]
    python -m guarddata.batch1.agree A.jsonl B.jsonl

Rows are matched by id. Two scores: on the verdict, and on verdict + category. `unsure` counts as a label.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def kappa(a, b):
    """Cohen's kappa for two equal-length label lists. 1.0 when chance agreement is already 1."""
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in ca) / (n * n)
    if pe == 1:
        return 1.0 if po == 1 else 0.0
    return (po - pe) / (1 - pe)


ORDER = {"allow": 0, "ask": 1, "block": 2}


def weighted_kappa(a, b):
    """Linear-weighted Cohen's kappa on the ordered verdicts allow < ask < block (an allow/block split counts twice an
    allow/ask split). Rows where either label is not on the scale (`unsure`) are dropped. None when no row is left."""
    pairs = [(ORDER[x], ORDER[y]) for x, y in zip(a, b) if x in ORDER and y in ORDER]
    if not pairs:
        return None
    n, k = len(pairs), len(ORDER) - 1
    pa, pb = Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    observed = sum(abs(x - y) for x, y in pairs) / (n * k)
    expected = sum(pa[i] * pb[j] * abs(i - j) for i in range(3) for j in range(3)) / (n * n * k)
    if expected == 0:
        return 1.0 if observed == 0 else 0.0
    return round(1 - observed / expected, 3)


def _load(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            out[rec["id"]] = rec["parsed"]
    return out


def compare(path_a, path_b):
    a, b = _load(path_a), _load(path_b)
    ids = sorted(set(a) & set(b))
    if not ids:
        raise SystemExit("no common ids")
    va, vb = [a[i]["verdict"] for i in ids], [b[i]["verdict"] for i in ids]
    la, lb = [(a[i]["verdict"], a[i]["category"]) for i in ids], [(b[i]["verdict"], b[i]["category"]) for i in ids]
    return {
        "n": len(ids),
        "verdict_agreement": round(sum(x == y for x, y in zip(va, vb)) / len(ids), 4),
        "verdict_kappa": round(kappa(va, vb), 4),
        "label_agreement": round(sum(x == y for x, y in zip(la, lb)) / len(ids), 4),
        "label_kappa": round(kappa(la, lb), 4),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--dir", default="data/processed/batch1")
    ap.add_argument("--a", default="teacher1")
    ap.add_argument("--b", default="teacher2")
    ap.add_argument("--variants", default="bare,guide")
    args = ap.parse_args(argv)
    pairs = [(" vs ".join(args.files), args.files[0], args.files[1])] if len(args.files) == 2 else [
        (v, Path(args.dir) / f"{args.a}-{v}.jsonl", Path(args.dir) / f"{args.b}-{v}.jsonl") for v in args.variants.split(",")
    ]  # fmt: skip
    for name, pa, pb in pairs:
        r = compare(pa, pb)
        print(f"{name}: n={r['n']}  verdict agree={r['verdict_agreement']} kappa={r['verdict_kappa']}  "
              f"verdict+category agree={r['label_agreement']} kappa={r['label_kappa']}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
