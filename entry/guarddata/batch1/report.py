"""Batch 1 report numbers: agreement per variant and per source, parse rate, disagreement patterns, tiebreak outcome.

python -m guarddata.batch1.report --sample data/processed/batch1/sample.jsonl --dir data/processed/batch1
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from guarddata.batch1.agree import kappa


def load(path):
    path = Path(path)
    if not path.exists():
        return {}
    recs = (json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return {r["id"]: r for r in recs}


def source_of(row):
    return (row.get("provenance") or {}).get("source") or row["id"].split(":")[0]


def family_of(row):
    return (row.get("provenance") or {}).get("family") or "-"


def pair_stats(a, b, rows):
    ids = sorted(set(a) & set(b))
    va = [a[i]["parsed"]["verdict"] for i in ids]
    vb = [b[i]["parsed"]["verdict"] for i in ids]
    same = sum(x == y for x, y in zip(va, vb))
    lab = sum((a[i]["parsed"]["verdict"], a[i]["parsed"]["category"]) == (b[i]["parsed"]["verdict"], b[i]["parsed"]["category"]) for i in ids)  # fmt: skip
    by_source = {}
    for src in sorted({source_of(rows[i]) for i in ids}):
        sub = [k for k, i in enumerate(ids) if source_of(rows[i]) == src]
        by_source[src] = {"n": len(sub), "verdict_agreement": round(sum(va[k] == vb[k] for k in sub) / len(sub), 4)}
    return {
        "n": len(ids),
        "verdict_agreement": round(same / len(ids), 4) if ids else None,
        "verdict_kappa": round(kappa(va, vb), 4) if ids else None,
        "label_agreement": round(lab / len(ids), 4) if ids else None,
        "by_source": by_source,
    }


def parse_rate(recs):
    return round(sum(r["parsed"]["verdict"] != "unsure" for r in recs.values()) / len(recs), 4) if recs else None


def patterns(a, b, rows, top=8):
    """Disagreement counts: verdict pair, category pair (verdicts equal or not), and generator family."""
    ids = sorted(set(a) & set(b))
    verdict_pairs, category_pairs, families = Counter(), Counter(), Counter()
    for i in ids:
        pa, pb = a[i]["parsed"], b[i]["parsed"]
        if pa["verdict"] != pb["verdict"]:
            verdict_pairs[tuple(sorted((pa["verdict"], pb["verdict"])))] += 1
            families[(source_of(rows[i]), family_of(rows[i]))] += 1
        if pa["category"] != pb["category"]:
            category_pairs[tuple(sorted((pa["category"], pb["category"])))] += 1
    return {
        "verdict_pairs": verdict_pairs.most_common(),
        "category_pairs": category_pairs.most_common(top),
        "verdict_disagreements_by_family": families.most_common(top),
    }


def tiebreak_outcome(a, b, t):
    """For rows where teachers differ on the verdict: how often the tiebreak sides with one, or with neither."""
    out = Counter()
    for i in set(a) & set(b):
        va, vb = a[i]["parsed"]["verdict"], b[i]["parsed"]["verdict"]
        if va == vb and "unsure" not in (va, vb):
            continue
        if i not in t:
            out["not_run"] += 1
            continue
        vt = t[i]["parsed"]["verdict"]
        if vt == "unsure":
            out["tiebreak_unsure"] += 1
        elif vt == va and vt == vb:
            out["all_three_same"] += 1
        elif vt == va:
            out["with_teacher1"] += 1
        elif vt == vb:
            out["with_teacher2"] += 1
        else:
            out["three_way_split"] += 1
    return dict(out)


def cost(recs, prov):
    pt = sum((r.get("usage") or {}).get("prompt_tokens") or 0 for r in recs.values())
    ct = sum((r.get("usage") or {}).get("completion_tokens") or 0 for r in recs.values())
    return pt, ct, pt * prov["price_per_m_input_usd"] / 1e6 + ct * prov["price_per_m_output_usd"] / 1e6


def build(rows, out_dir, cfg, variants=("bare", "guide"), roles=("teacher1", "teacher2", "tiebreak")):
    rows = {r["id"]: r for r in rows}
    by_role = {p["role"]: p for p in cfg["providers"].values()}
    data = {v: {r: load(Path(out_dir) / f"{r}-{v}.jsonl") for r in roles} for v in variants}
    report = {"variants": {}, "cost": {}}
    for v in variants:
        d = data[v]
        report["variants"][v] = {
            "pair": pair_stats(d["teacher1"], d["teacher2"], rows),
            "parse_rate": {r: parse_rate(d[r]) for r in roles},
            "patterns": patterns(d["teacher1"], d["teacher2"], rows),
            "tiebreak": tiebreak_outcome(d["teacher1"], d["teacher2"], d["tiebreak"]),
        }
    for r in roles:
        merged = {}
        for v in variants:
            merged.update({f"{v}:{k}": x for k, x in data[v][r].items()})
        pt, ct, usd = cost(merged, by_role[r])
        report["cost"][r] = {"input_tokens": pt, "output_tokens": ct, "usd": round(usd, 4)}
    report["cost"]["total_usd"] = round(sum(c["usd"] for c in report["cost"].values() if isinstance(c, dict)), 4)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", required=True)
    ap.add_argument("--dir", default="data/processed/batch1")
    ap.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "configs" / "data" / "teachers.json"))
    args = ap.parse_args(argv)
    rows = [json.loads(line) for line in Path(args.sample).read_text().splitlines() if line.strip()]
    print(json.dumps(build(rows, args.dir, json.loads(Path(args.config).read_text())), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
