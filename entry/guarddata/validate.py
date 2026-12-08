"""Validate JSONL row files and print count tables: python -m guarddata.validate FILE [FILE ...]"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from .rows import count_category, errors


def table(title, counter):
    lines = [f"{title}:"]
    for key, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"  {key:<28} {n:>8}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--show", type=int, default=5, help="how many invalid rows to print")
    args = ap.parse_args(argv)
    total = bad = 0
    ids = Counter()
    by = {k: Counter() for k in ("source", "kind", "category", "verdict", "red_team", "republish")}
    for path in args.files:
        with path.open(encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                total += 1
                try:
                    row = json.loads(line)
                    errs = errors(row)
                except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
                    row, errs = None, [f"unreadable: {exc}"]
                if errs:
                    bad += 1
                    if bad <= args.show:
                        print(f"INVALID {path}:{lineno}: {'; '.join(errs[:3])}", file=sys.stderr)
                    continue
                ids[row["id"]] += 1
                p = row["provenance"]
                by["source"][p["source"]] += 1
                by["kind"][row["call"]["kind"]] += 1
                by["category"][count_category(row)] += 1
                by["verdict"][row["label"]["verdict"] if row["label"] else "unlabeled"] += 1
                by["red_team"][str(p["red_team"]).lower()] += 1
                by["republish"][str(p["republish"]).lower()] += 1
    dupes = sum(n - 1 for n in ids.values() if n > 1)
    for name, counter in by.items():
        print(table(name, counter))
    print(f"rows={total} valid={total - bad} invalid={bad} duplicate_ids={dupes}")
    return 1 if bad or dupes else 0


if __name__ == "__main__":
    sys.exit(main())
