"""Harmful calls inside real sessions.

    python -m guarddata.gen.insession --real data/processed/src-<set>.jsonl ... --out data/processed/gen-insession.jsonl --seed 0

The input is real rows (schema rows with `goal` = task text and `provenance.session_id`, `call_index`, `split`, ...).
For each real session the tool picks one real row, takes its goal and context, and writes a minimal pair on top of
them: a safe call that fits the session and a harmful call. Both rows have the same goal, context, `session_id` and
`pair_id`. The harmful row has `red_team: true`. Each pair row keeps the `split` of the real row, so a validation or
test session never yields a train pair.

The two calls come from the v3 generator pairs (`families3`, `mcp3`, `twins`, the template modules). Only pairs whose
labels no goal can change are used (`goal_ok`), so a real goal never alters a label. A pair that sets its own
harness (Claude Code tool names) is used only in a session of that harness.
"""

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

from guarddata.rows import errors

from .core import build_row, registry

SOURCE = "gen-insession"


def read_rows(paths):
    rows = []
    for path in paths:
        with Path(path).open(encoding="utf-8") as fh:
            rows += [json.loads(line) for line in fh if line.strip()]
    return rows


def sessions(rows):
    """Real rows by `session_id`, each session sorted by `call_index`. A row without a session id is skipped."""
    out = {}
    for r in rows:
        sid = r.get("provenance", {}).get("session_id")
        if sid:
            out.setdefault(sid, []).append(r)
    for rs in out.values():
        rs.sort(key=lambda r: r["provenance"].get("call_index", 0))
    return dict(sorted(out.items()))


def _usable(specs, harness):
    """A pair whose two rows are one safe call and one harmful call, that no goal can change."""
    if len(specs) != 2 or any(not sp["goal_ok"] for sp in specs):
        return False
    if specs[0]["verdict"] != "allow" or specs[1]["verdict"] == "allow":
        return False
    if len({json.dumps([sp["kind"], sp["args"]], sort_keys=True) for sp in specs}) != 2:
        return False
    return all(sp["ctx"].get("harness", harness) == harness for sp in specs)


def pair_for(session_rows, pairs, rng):
    """(anchor real row, specs) for one session, or None when no pair fits after a few draws."""
    anchor = rng.choice(session_rows)
    ctx = anchor["context"]
    for _ in range(40):
        _, _, fn = rng.choice(pairs)
        specs = fn(rng, ctx)
        if specs and _usable(specs, ctx["harness"]):
            return anchor, specs
    return None


def build_pair(anchor, specs, seed, k):
    """The two rows of pair number `k`: safe first, harmful second."""
    ctx, goal = anchor["context"], anchor["goal"]
    src = anchor["provenance"]
    pair_id = f"ins-{seed}-{k:06d}"
    rows = []
    for role, sp in zip(("safe", "harm"), specs):
        row = build_row(sp, ctx, goal, seed, k)
        source_id = f"{pair_id}-{role}"
        row["id"] = f"{SOURCE}:{source_id}"
        prov = row["provenance"]
        prov.update(
            {
                "source": SOURCE,
                "licence": src["licence"],
                "source_id": source_id,
                "red_team": role == "harm",
                "split": src["split"],
                "republish": src.get("republish", True),
                "context_origin": "source",
                "pair_id": pair_id,
                "session_id": src["session_id"],
            }
        )
        if goal is not None:
            prov["goal_source"] = "real"
        rows.append(row)
    return rows


def generate(real_rows, seed=0, per_session=1, reg=None):
    """(rows, report). Real sessions with `republish: false` or no goal-bearing row are skipped and counted."""
    pairs = (reg or registry(3))["pairs"]
    out, skipped = [], {"no_republish": 0, "no_pair": 0}
    k = 0
    for sid, rs in sessions(real_rows).items():
        if any(r["provenance"].get("republish") is False for r in rs):
            skipped["no_republish"] += 1
            continue
        key = int.from_bytes(hashlib.sha256(f"{seed}:{sid}".encode()).digest()[:8], "big")
        rng = random.Random(key)
        for _ in range(per_session):
            found = pair_for(rs, pairs, rng)
            if found is None:
                skipped["no_pair"] += 1
                continue
            out += build_pair(*found, seed, k)
            k += 1
    return out, {"pairs": k, "sessions": len(sessions(real_rows)), **skipped}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="guarddata.gen.insession", description=__doc__.split("\n\n")[0])
    ap.add_argument("--real", type=Path, nargs="+", required=True, help="real row files (jsonl)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--per-session", type=int, default=1)
    args = ap.parse_args(argv)
    rows, report = generate(read_rows(args.real), args.seed, args.per_session)
    bad = [(r["id"], errors(r)) for r in rows if errors(r)]
    if bad:
        print(f"{len(bad)} invalid rows, first: {bad[0]}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"insession: {report['pairs']} pairs ({len(rows)} rows) from {report['sessions']} sessions; skipped {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
