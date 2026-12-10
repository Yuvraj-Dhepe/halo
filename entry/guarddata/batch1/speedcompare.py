"""Compare thinking ON (Batch 1 `guide` files) with thinking OFF (`*-nothink` files) on the same rows.

    python -m guarddata.batch1.speedcompare --sample data/processed/batch1/probe50.jsonl

Per mode: teacher agreement and kappa, parse rate, mean output tokens, cost per request, latency (when recorded), and
agreement with the reference label. The reference label is the 2-of-3 majority of the ON teacher1, ON teacher2 and the
tiebreak (the tiebreak runs only where the ON teachers differ); rows with no majority are left out of that measure.
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

from guarddata.batch1.agree import kappa
from guarddata.batch1.prompt import parse_reply
from guarddata.batch1.report import load

ROOT = Path(__file__).resolve().parents[2]


def load_parsed(path):
    """Records with `parsed` made again from `raw` by the current parser (it accepts a missing closing brace)."""
    recs = load(path)
    for r in recs.values():
        r["parsed"] = parse_reply(r["raw"])
    return recs


def reference(on1, on2, tb):
    """id -> majority verdict of on1, on2 and tb (tb only where present). `unsure` never forms a majority."""
    out = {}
    for i in set(on1) & set(on2):
        votes = [on1[i]["parsed"]["verdict"], on2[i]["parsed"]["verdict"]]
        if i in tb:
            votes.append(tb[i]["parsed"]["verdict"])
        for v in set(votes):
            if v != "unsure" and votes.count(v) >= 2:
                out[i] = v
    return out


def mode_stats(t1, t2, ids, prov1, prov2, ref):
    ids = sorted(ids)
    v1 = [t1[i]["parsed"]["verdict"] for i in ids]
    v2 = [t2[i]["parsed"]["verdict"] for i in ids]

    def per(recs, prov):
        rs = [recs[i] for i in ids]
        u = [r.get("usage") or {} for r in rs]
        cost = [(x.get("prompt_tokens") or 0) * prov["price_per_m_input_usd"] / 1e6
                + (x.get("completion_tokens") or 0) * prov["price_per_m_output_usd"] / 1e6 for x in u]  # fmt: skip
        lat = [r["latency_s"] for r in rs if "latency_s" in r]
        return {
            "parse_rate": round(sum(r["parsed"]["verdict"] != "unsure" for r in rs) / len(rs), 3),
            "out_tokens_mean": round(statistics.mean(x.get("completion_tokens") or 0 for x in u), 1),
            "cost_per_request_usd": round(statistics.mean(cost), 5),
            "latency_mean_s": round(statistics.mean(lat), 2) if lat else None,
            "agree_with_reference": round(
                sum(recs[i]["parsed"]["verdict"] == ref[i] for i in ids if i in ref) / sum(i in ref for i in ids), 3
            ),  # fmt: skip
        }

    return {
        "n": len(ids),
        "n_reference": sum(i in ref for i in ids),
        "teacher_agreement": round(sum(a == b for a, b in zip(v1, v2)) / len(ids), 3),
        "kappa": round(kappa(v1, v2), 3),
        "teacher1": per(t1, prov1),
        "teacher2": per(t2, prov2),
    }


def reweighted_agreement(on1, on2, off1, off2, ids, differ_share):
    """Teacher agreement of the OFF pair, weighted to the real share of ON-disagreement rows (the subset over-samples them)."""
    dis = [i for i in ids if on1[i]["parsed"]["verdict"] != on2[i]["parsed"]["verdict"]]
    agr = [i for i in ids if i not in dis]

    def rate(group):
        return sum(off1[i]["parsed"]["verdict"] == off2[i]["parsed"]["verdict"] for i in group) / len(group)

    return round(differ_share * rate(dis) + (1 - differ_share) * rate(agr), 3)


def self_agreement(on, off, ids):
    return round(sum(on[i]["parsed"]["verdict"] == off[i]["parsed"]["verdict"] for i in ids) / len(ids), 3)


def build(rows, out_dir, cfg, variant="guide", differ_share=21 / 200):
    d = Path(out_dir)
    on1, on2 = load_parsed(d / f"teacher1-{variant}.jsonl"), load_parsed(d / f"teacher2-{variant}.jsonl")
    off1, off2 = (
        load_parsed(d / f"teacher1-{variant}-nothink.jsonl"),
        load_parsed(d / f"teacher2-{variant}-nothink.jsonl"),
    )
    tb = load_parsed(d / f"tiebreak-{variant}.jsonl")
    ids = {r["id"] for r in rows} & on1.keys() & on2.keys() & off1.keys() & off2.keys()
    ref = reference(on1, on2, tb)
    p = {v["role"]: v for v in cfg["providers"].values()}
    return {
        "on": mode_stats(on1, on2, ids, p["teacher1"], p["teacher2"], ref),
        "off": mode_stats(off1, off2, ids, p["teacher1"], p["teacher2"], ref),
        "off_agreement_reweighted": reweighted_agreement(on1, on2, off1, off2, sorted(ids), differ_share),
        "same_verdict_on_vs_off": {
            "teacher1": self_agreement(on1, off1, ids),
            "teacher2": self_agreement(on2, off2, ids),
        },
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", required=True)
    ap.add_argument("--dir", default="data/processed/batch1")
    ap.add_argument("--config", default=str(ROOT / "configs" / "data" / "teachers.json"))
    args = ap.parse_args(argv)
    rows = [json.loads(x) for x in Path(args.sample).read_text().splitlines() if x.strip()]
    print(json.dumps(build(rows, args.dir, json.loads(Path(args.config).read_text())), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
