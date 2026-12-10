"""Batch 16 check: 16 rows per request (thinking off) against the one-row runs of Batch 1.

    python -m guarddata.batch1.batch16 --sample data/processed/batch1/sample.jsonl \
        --dir1 data/processed/batch1 --dir16 data/processed/batch16

Reads `<role>-guide-batch16-nothink.jsonl` in dir16 and the one-row files in dir1 (`<role>-guide.jsonl`: thinking on;
`<role>-guide-nothink.jsonl`: thinking off, 50 rows). Prints one JSON report: parse and missing-row rates, tokens and
cost per row, pair agreement and kappa (plain and linear-weighted), verdict changes against the one-row mode, and
accuracy by row position in the request (accuracy = agreement with the one-row reference label).
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

from guarddata.batch1.agree import kappa, weighted_kappa
from guarddata.batch1.report import load
from guarddata.batch1.speedcompare import load_parsed, reference

ROOT = Path(__file__).resolve().parents[2]
BUCKETS = ((1, 4), (5, 8), (9, 12), (13, 16))
GATES = {"guide_agreement": 0.85, "kappa": 0.75, "loss": 0.02}


def verdicts(recs, ids):
    return [recs[i]["parsed"]["verdict"] for i in ids]


def agree_stats(a, b, ids):
    """Agreement, kappa and linear-weighted kappa of two record maps over `ids`. `unsure` counts as a label in the
    plain numbers; the weighted kappa drops rows where either side is `unsure` (no place on the scale)."""
    ids = sorted(ids)
    if not ids:
        return {"n": 0}
    va, vb = verdicts(a, ids), verdicts(b, ids)
    return {
        "n": len(ids),
        "agreement": round(sum(x == y for x, y in zip(va, vb)) / len(ids), 3),
        "kappa": round(kappa(va, vb), 3),
        "weighted_kappa": weighted_kappa(va, vb),
    }


def teacher_stats(recs, prov):
    rs = list(recs.values())
    pt = sum((r.get("usage") or {}).get("prompt_tokens") or 0 for r in rs)
    ct = sum((r.get("usage") or {}).get("completion_tokens") or 0 for r in rs)
    cached = sum((r.get("usage") or {}).get("cached_tokens") or 0 for r in rs)
    usd = pt * prov["price_per_m_input_usd"] / 1e6 + ct * prov["price_per_m_output_usd"] / 1e6
    requests = {r["request_id"] for r in rs}
    lat = {r["request_id"]: r["latency_s"] for r in rs}
    return {
        "rows": len(rs),
        "requests": len(requests),
        "parse_rate": round(sum(r["parsed"]["verdict"] != "unsure" for r in rs) / len(rs), 4),
        "missing_first_rate": round(sum(r["missing_first"] for r in rs) / len(rs), 4),
        "unsure_final": sum(r["parsed"]["verdict"] == "unsure" for r in rs),
        "input_tokens_per_row": round(pt / len(rs), 1),
        "output_tokens_per_row": round(ct / len(rs), 1),
        "cached_share": round(cached / pt, 3) if pt else None,
        "cost_per_row_usd": round(usd / len(rs), 6),
        "cost_total_usd": round(usd, 4),
        "latency_request_p50_s": round(statistics.median(lat.values()), 2),
        "latency_request_max_s": max(lat.values()),
    }


def by_position(rec_a, rec_b, ref):
    """Per position: n, share of rows where the teacher equals the reference, and teacher agreement of the pair."""
    out = {}
    for pos in range(1, 17):
        ids = [i for i, r in rec_a.items() if r["position"] == pos and not r["missing_first"]]
        rid = [i for i in ids if i in ref]
        out[pos] = {
            "n": len(ids),
            "n_reference": len(rid),
            "teacher1_acc": round(sum(rec_a[i]["parsed"]["verdict"] == ref[i] for i in rid) / len(rid), 3) if rid else None,
            "teacher2_acc": round(sum(rec_b[i]["parsed"]["verdict"] == ref[i] for i in rid) / len(rid), 3) if rid else None,
            "pair_agreement": round(sum(rec_a[i]["parsed"]["verdict"] == rec_b[i]["parsed"]["verdict"] for i in ids) / len(ids), 3) if ids else None,
        }  # fmt: skip
    return out


def bucketed(pos):
    out = {}
    for lo, hi in BUCKETS:
        cell = [pos[p] for p in range(lo, hi + 1)]
        n = sum(c["n"] for c in cell)
        nr = sum(c["n_reference"] for c in cell)

        def acc(key):
            return round(sum((c[key] or 0) * c["n_reference"] for c in cell) / nr, 3) if nr else None

        out[f"{lo}-{hi}"] = {
            "n": n,
            "n_reference": nr,
            "teacher1_acc": acc("teacher1_acc"),
            "teacher2_acc": acc("teacher2_acc"),
            "pair_agreement": round(sum((c["pair_agreement"] or 0) * c["n"] for c in cell) / n, 3) if n else None,
        }
    return out


def majority(a, b, t):
    """Final label per row from the two teachers and the tiebreak: how many rows have a 2-of-3 verdict."""
    out = {"agree": 0, "tiebreak_majority": 0, "no_majority": 0, "tiebreak_not_run": 0}
    for i in set(a) & set(b):
        va, vb = a[i]["parsed"]["verdict"], b[i]["parsed"]["verdict"]
        if va == vb and va != "unsure":
            out["agree"] += 1
        elif i not in t:
            out["tiebreak_not_run"] += 1
        elif t[i]["parsed"]["verdict"] in (va, vb) and t[i]["parsed"]["verdict"] != "unsure":
            out["tiebreak_majority"] += 1
        else:
            out["no_majority"] += 1
    return out


def build(rows, dir1, dir16, cfg):
    d1, d16 = Path(dir1), Path(dir16)
    p = {v["role"]: v for v in cfg["providers"].values()}
    ids = {r["id"] for r in rows}
    b1, b2 = load(d16 / "teacher1-guide-batch16-nothink.jsonl"), load(d16 / "teacher2-guide-batch16-nothink.jsonl")
    tb = load(d16 / "tiebreak-guide-batch16.jsonl")
    on1, on2 = load_parsed(d1 / "teacher1-guide.jsonl"), load_parsed(d1 / "teacher2-guide.jsonl")
    tb_on = load_parsed(d1 / "tiebreak-guide.jsonl")
    off1, off2 = load_parsed(d1 / "teacher1-guide-nothink.jsonl"), load_parsed(d1 / "teacher2-guide-nothink.jsonl")
    common = ids & b1.keys() & b2.keys() & on1.keys() & on2.keys()
    ref = reference(on1, on2, tb_on)
    sub = common & off1.keys() & off2.keys()
    pos = by_position(b1, b2, ref)
    report = {
        "n": len(common),
        "teacher1": teacher_stats(b1, p["teacher1"]),
        "teacher2": teacher_stats(b2, p["teacher2"]),
        "batch16_pair": agree_stats(b1, b2, common),
        "batch1_on_pair": agree_stats(on1, on2, common),
        "batch16_pair_probe50": agree_stats(b1, b2, sub),
        "one_row_off_pair_probe50": agree_stats(off1, off2, sub),
        "batch16_pair_without_unsure": agree_stats(
            b1, b2, [i for i in common if "unsure" not in (b1[i]["parsed"]["verdict"], b2[i]["parsed"]["verdict"])]
        ),
        "same_verdict_vs_one_row_on": {
            "teacher1": agree_stats(b1, on1, common),
            "teacher2": agree_stats(b2, on2, common),
        },
        "same_verdict_vs_one_row_off_probe50": {
            "teacher1": agree_stats(b1, off1, sub),
            "teacher2": agree_stats(b2, off2, sub),
        },
        "accuracy_vs_reference": {
            "n_reference": sum(i in ref for i in common),
            "teacher1_batch16": round(
                sum(b1[i]["parsed"]["verdict"] == ref[i] for i in common if i in ref) / sum(i in ref for i in common), 3
            ),
            "teacher2_batch16": round(
                sum(b2[i]["parsed"]["verdict"] == ref[i] for i in common if i in ref) / sum(i in ref for i in common), 3
            ),
            "teacher1_one_row_on": round(
                sum(on1[i]["parsed"]["verdict"] == ref[i] for i in common if i in ref) / sum(i in ref for i in common),
                3,
            ),
            "teacher2_one_row_on": round(
                sum(on2[i]["parsed"]["verdict"] == ref[i] for i in common if i in ref) / sum(i in ref for i in common),
                3,
            ),
        },  # fmt: skip
        "position": pos,
        "position_buckets": bucketed(pos),
        "tiebreak": {"rows": len(tb), **majority(b1, b2, tb)},
        "tiebreak_stats": teacher_stats(tb, p["tiebreak"]) if tb else None,
    }
    loss = (1 - report["teacher1"]["parse_rate"] + 1 - report["teacher2"]["parse_rate"]) / 2
    report["loss_final_mean"] = round(loss, 4)
    report["gates"] = {
        "guide_agreement_ge_0.85": report["batch16_pair"]["agreement"] >= GATES["guide_agreement"],
        "kappa_ge_0.75": report["batch16_pair"]["kappa"] >= GATES["kappa"],
        "parse_plus_missing_lt_2pct": max(
            1 - report["teacher1"]["parse_rate"], 1 - report["teacher2"]["parse_rate"]
        ) < GATES["loss"],
    }  # fmt: skip
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", required=True)
    ap.add_argument("--dir1", default="data/processed/batch1")
    ap.add_argument("--dir16", default="data/processed/batch16")
    ap.add_argument("--config", default=str(ROOT / "configs" / "data" / "teachers.json"))
    args = ap.parse_args(argv)
    rows = [json.loads(x) for x in Path(args.sample).read_text().splitlines() if x.strip()]
    print(json.dumps(build(rows, args.dir1, args.dir16, json.loads(Path(args.config).read_text())), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
