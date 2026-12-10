"""Hybrid labeling pipeline report: first pass (thinking off, N rows per request), thinking-on re-ask of the
disagreements, tiebreak, owner queue.

    python -m guarddata.batch1.hybrid --sample data/processed/batch1/sample.jsonl --dir data/processed/batch64

Files in --dir: `teacher{1,2}-guide-batch-nothink.jsonl` (first pass), `teacher{1,2}-guide-batch.jsonl` (step 2, only the
first-pass disagreements), `tiebreak-guide-batch.jsonl` (step 3, only the step 2 disagreements).
Final label of a row: both teachers agree (not `unsure`) in the first pass, else in step 2, else 2 of 3 with the
tiebreak (the two step 2 votes and the tiebreak vote), else none: the row goes to the owner queue.
"""

import argparse
import json
import sys
from pathlib import Path

from guarddata.batch1.agree import kappa
from guarddata.batch1.batch16 import GATES, agree_stats, teacher_stats
from guarddata.batch1.report import load
from guarddata.batch1.speedcompare import load_parsed, reference

ROOT = Path(__file__).resolve().parents[2]
GROUP = 16  # positions per accuracy group
MAX_GROUP_DROP = 0.05  # a position group may be at most this far under the batch16 accuracy of the same teacher


def verdict(recs, i):
    r = recs.get(i)
    return r["parsed"]["verdict"] if r else None


def agreed(a, b, i):
    """The verdict when both teachers give the same non-`unsure` verdict on row i, else None."""
    va, vb = verdict(a, i), verdict(b, i)
    return va if va is not None and va == vb and va != "unsure" else None


def category(recs, i):
    r = recs.get(i)
    return r["parsed"]["category"] if r else None


def settled(a, b, i):
    """Pass-1 rule: `agreed`, and for `ask` or `block` the same category too. A verdict agreement with different
    categories is not settled: the row goes to pass 2, not to the category of teacher 1."""
    v = agreed(a, b, i)
    return v if v == "allow" or (v and category(a, i) == category(b, i)) else None


def final_labels(ids, p1a, p1b, s2a, s2b, tb):
    """id -> (label or None, stage). Stages: first, step2, tiebreak, owner."""
    out = {}
    for i in ids:
        v = settled(p1a, p1b, i)
        if v:
            out[i] = (v, "first")
            continue
        v = agreed(s2a, s2b, i)
        if v:
            out[i] = (v, "step2")
            continue
        votes = [x for x in (verdict(s2a, i), verdict(s2b, i), verdict(tb, i)) if x and x != "unsure"]
        winner = next((x for x in set(votes) if votes.count(x) >= 2), None)
        out[i] = (winner, "tiebreak") if winner else (None, "owner")
    return out


def batch16_final(ids, d16):
    """The batch16 final label: agree, else the 2-of-3 with the tiebreak. None for rows with no majority."""
    a, b = load(d16 / "teacher1-guide-batch16-nothink.jsonl"), load(d16 / "teacher2-guide-batch16-nothink.jsonl")
    tb = load(d16 / "tiebreak-guide-batch16.jsonl")
    out = {}
    for i in ids:
        v = agreed(a, b, i)
        if not v:
            votes = [x for x in (verdict(a, i), verdict(b, i), verdict(tb, i)) if x and x != "unsure"]
            v = next((x for x in set(votes) if votes.count(x) >= 2), None)
        out[i] = v
    return out


def match(x, y):
    ids = [i for i in x if x[i] and y.get(i)]
    return {"n": len(ids), "agreement": round(sum(x[i] == y[i] for i in ids) / len(ids), 3) if ids else None}


def groups(rec_a, rec_b, ref, size=GROUP):
    """Per position group: rows, accuracy of each teacher against `ref`, teacher agreement. Rows missing in the first
    reply are included (they were asked again at position 1, so they cannot be placed)."""
    cells = {}
    for i, r in rec_a.items():
        if r["missing_first"]:
            continue
        g = (r["position"] - 1) // size
        c = cells.setdefault(g, {"ids": []})
        c["ids"].append(i)
    out = {}
    for g, c in sorted(cells.items()):
        ids = c["ids"]
        rid = [i for i in ids if i in ref]
        out[f"{g * size + 1}-{(g + 1) * size}"] = {
            "n": len(ids),
            "n_reference": len(rid),
            "teacher1_acc": round(sum(rec_a[i]["parsed"]["verdict"] == ref[i] for i in rid) / len(rid), 3) if rid else None,
            "teacher2_acc": round(sum(rec_b[i]["parsed"]["verdict"] == ref[i] for i in rid) / len(rid), 3) if rid else None,
            "pair_agreement": round(sum(rec_a[i]["parsed"]["verdict"] == rec_b[i]["parsed"]["verdict"] for i in ids) / len(ids), 3),
        }  # fmt: skip
    return out


def accuracy(recs, ref, ids):
    rid = [i for i in ids if i in ref and i in recs]
    return round(sum(recs[i]["parsed"]["verdict"] == ref[i] for i in rid) / len(rid), 3)


def stage_cost(recs, prov):
    return teacher_stats(recs, prov)["cost_total_usd"] if recs else 0.0


def stage_wall(path_stats, role, variant, thinking):
    """Wall seconds of the last stats.jsonl line that matches (run-pool stats are per role and variant)."""
    p = Path(path_stats)
    if not p.exists():
        return None
    rows = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    rows = [r for r in rows if r.get("role") == role and r.get("variant") == variant and r.get("thinking") == thinking]
    return rows[-1]["wall_s"] if rows else None


def build(rows, dir_new, dir1, dir16, cfg):
    dn, d1, d16 = Path(dir_new), Path(dir1), Path(dir16)
    p = {v["role"]: v for v in cfg["providers"].values()}
    ids = sorted(r["id"] for r in rows)
    p1a, p1b = load(dn / "teacher1-guide-batch-nothink.jsonl"), load(dn / "teacher2-guide-batch-nothink.jsonl")
    s2a, s2b = load(dn / "teacher1-guide-batch.jsonl"), load(dn / "teacher2-guide-batch.jsonl")
    tb = load(dn / "tiebreak-guide-batch.jsonl")
    on1, on2 = load_parsed(d1 / "teacher1-guide.jsonl"), load_parsed(d1 / "teacher2-guide.jsonl")
    tb_on = load_parsed(d1 / "tiebreak-guide.jsonl")
    ref_on = reference(on1, on2, tb_on)  # final labels of the one-row thinking-on run
    b16a, b16b = load(d16 / "teacher1-guide-batch16-nothink.jsonl"), load(d16 / "teacher2-guide-batch16-nothink.jsonl")
    common = [i for i in ids if i in p1a and i in p1b]
    pair = agree_stats(p1a, p1b, common)
    ref16 = batch16_final(ids, d16)
    final = final_labels(common, p1a, p1b, s2a, s2b, tb)
    lab = {i: v for i, (v, _) in final.items()}
    stage = {k: sum(s == k for _, s in final.values()) for k in ("first", "step2", "tiebreak", "owner")}
    n = len(common)
    first_dis = [i for i in common if not settled(p1a, p1b, i)]
    step2_n = len([i for i in first_dis if i in s2a and i in s2b])
    step2_dis = [i for i in first_dis if not agreed(s2a, s2b, i)]
    dist = {}
    for v in lab.values():
        dist[v or "owner_queue"] = dist.get(v or "owner_queue", 0) + 1
    gp = groups(p1a, p1b, ref_on)
    b16_acc = {"teacher1": accuracy(b16a, ref_on, ids), "teacher2": accuracy(b16b, ref_on, ids)}
    drop = {}
    for g, c in gp.items():
        drop[g] = {
            "teacher1": round(c["teacher1_acc"] - b16_acc["teacher1"], 3),
            "teacher2": round(c["teacher2_acc"] - b16_acc["teacher2"], 3),
        }
    report = {
        "n": n,
        "first_pass": {
            "pair": pair,
            "teacher1": teacher_stats(p1a, p["teacher1"]),
            "teacher2": teacher_stats(p1b, p["teacher2"]),
            "missing_first": {
                "teacher1": sum(r["missing_first"] for r in p1a.values()),
                "teacher2": sum(r["missing_first"] for r in p1b.values()),
            },  # fmt: skip
            "unsure": {
                "teacher1": sum(verdict(p1a, i) == "unsure" for i in common),
                "teacher2": sum(verdict(p1b, i) == "unsure" for i in common),
            },  # fmt: skip
            "groups": gp,
            "batch16_accuracy_vs_reference": b16_acc,
            "group_minus_batch16": drop,
        },
        "step2": {
            "rows_sent": len(first_dis),
            "share_sent": round(len(first_dis) / n, 3),
            "rows_done": step2_n,
            "agreement": round(sum(bool(agreed(s2a, s2b, i)) for i in first_dis) / len(first_dis), 3)
            if first_dis
            else None,
            "teacher1": teacher_stats(s2a, p["teacher1"]) if s2a else None,
            "teacher2": teacher_stats(s2b, p["teacher2"]) if s2b else None,
        },
        "tiebreak": {
            "rows_sent": len(step2_dis),
            "share_sent": round(len(step2_dis) / n, 3),
            "rows_done": len(tb),
            "majority": stage["tiebreak"],
            "stats": teacher_stats(tb, p["tiebreak"]) if tb else None,
        },
        "final": {
            "stages": stage,
            "shares": {k: round(v / n, 3) for k, v in stage.items()},
            "distribution": dist,
            "vs_batch16_final": match(lab, ref16),
            "vs_one_row_on_final": match(lab, ref_on),
            "batch16_final_n": sum(bool(v) for v in ref16.values()),
            "one_row_on_final_n": len(ref_on),
        },
        "first_pass_final_only_vs_one_row_on": match({i: agreed(p1a, p1b, i) for i in common}, ref_on),
    }
    v1 = [verdict(p1a, i) for i in common]
    v2 = [verdict(p1b, i) for i in common]
    report["first_pass"]["kappa_check"] = round(kappa(v1, v2), 3)
    loss = max(1 - report["first_pass"]["teacher1"]["parse_rate"], 1 - report["first_pass"]["teacher2"]["parse_rate"])
    worst = min(min(d["teacher1"], d["teacher2"]) for d in drop.values()) if drop else 0
    report["gates"] = {
        "agreement_ge_0.85": pair["agreement"] >= GATES["guide_agreement"],
        "kappa_ge_0.75": pair["kappa"] >= GATES["kappa"],
        "loss_lt_2pct": loss < GATES["loss"],
        "position_drop_le_0.05": worst >= -MAX_GROUP_DROP,
    }
    report["worst_group_drop"] = worst
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", required=True)
    ap.add_argument("--dir", default="data/processed/batch64")
    ap.add_argument("--dir1", default="data/processed/batch1")
    ap.add_argument("--dir16", default="data/processed/batch16")
    ap.add_argument("--config", default=str(ROOT / "configs" / "data" / "teachers.json"))
    args = ap.parse_args(argv)
    rows = [json.loads(x) for x in Path(args.sample).read_text().splitlines() if x.strip()]
    report = build(rows, args.dir, args.dir1, args.dir16, json.loads(Path(args.config).read_text()))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
