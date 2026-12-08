"""Dev score (D93): err_dev = 0.70 * err(val) + 0.30 * err(val-R), with bootstrap intervals and the stop rule.

err is the cost-weighted error in points (metrics.py). val resamples by row. val-R resamples by session:
whole sessions, with replacement, keyed by `provenance.session_id` of the gold row; a row without one is its own cluster.
The two sets are drawn jointly: each resample draws val and val-R, then combines them into err_dev.
A previous run is scored on the same draws, so every paired interval is new minus previous on the same resamples.
"""

import random

from .bootstrap import RESAMPLES, interval
from .metrics import COST, FAIL
from .run import load_labels, load_predictions, read_jsonl, score_rows

W_VAL, W_VALR = 0.70, 0.30
MIN_GAIN = 1.0  # points of err_dev (D93)


class Clusters:
    """Per-row costs (points) grouped by cluster key; one draw picks whole clusters with replacement."""

    def __init__(self, keys, *cost_series):
        order, idx = [], {}
        for i, k in enumerate(keys):
            if k not in idx:
                idx[k] = len(order)
                order.append([])
            order[idx[k]].append(i)
        self.counts = [len(g) for g in order]
        self.sums = [[sum(c[i] for i in g) for g in order] for c in cost_series]
        self.n_rows = len(keys)

    def err(self, picks, series=0):
        s, c = self.sums[series], self.counts
        return sum(s[p] for p in picks) / sum(c[p] for p in picks)

    def point(self, series=0):
        return sum(self.sums[series]) / self.n_rows

    def picks(self, rng):
        n = len(self.counts)
        return [rng.randrange(n) for _ in range(n)]


def row_costs(records):
    return [100 * COST[r["gold"]][r["pred"]] for r in records]


def parse_rate(records):
    return 1 - sum(r["pred"] == FAIL for r in records) / len(records)


def cluster_bootstrap(costs, keys, resamples=RESAMPLES, seed=0):
    """95% interval of mean cost (err) when whole clusters are resampled. Equal keys per row = a cluster each."""
    cl = Clusters(keys, costs)
    rng = random.Random(seed)
    return interval([cl.err(cl.picks(rng)) for _ in range(resamples)])


def paired_cluster_bootstrap(costs_new, costs_prev, keys, resamples=RESAMPLES, seed=0):
    """New minus previous err on the same resampled clusters."""
    cl = Clusters(keys, costs_new, costs_prev)
    rng = random.Random(seed)
    diffs = []
    for _ in range(resamples):
        p = cl.picks(rng)
        diffs.append(cl.err(p, 0) - cl.err(p, 1))
    return {"diff": cl.point(0) - cl.point(1), "ci95": interval(diffs)}


def dev_bootstrap(val_keys, valr_keys, val_costs, valr_costs, resamples=RESAMPLES, seed=0):
    """Joint draws. val_costs and valr_costs are lists of series (new first, previous second when given).

    Returns per-series intervals for val, val-R and err_dev, and the paired (series 0 minus series 1) ones.
    """
    k = len(val_costs)
    cv, cr = Clusters(val_keys, *val_costs), Clusters(valr_keys, *valr_costs)
    rv, rr = random.Random(seed), random.Random(seed + 1)
    runs = {"val": [[] for _ in range(k)], "valr": [[] for _ in range(k)], "dev": [[] for _ in range(k)]}
    for _ in range(resamples):
        pv, pr = cv.picks(rv), cr.picks(rr)
        for s in range(k):
            a, b = cv.err(pv, s), cr.err(pr, s)
            runs["val"][s].append(a)
            runs["valr"][s].append(b)
            runs["dev"][s].append(W_VAL * a + W_VALR * b)
    out = {name: [interval(r) for r in rs] for name, rs in runs.items()}
    if k == 2:
        out["diff"] = {name: interval([x - y for x, y in zip(rs[0], rs[1])]) for name, rs in runs.items()}
    return out


def err_dev(err_val, err_valr):
    return W_VAL * err_val + W_VALR * err_valr


def shares(err_val, err_valr):
    dev = err_dev(err_val, err_valr)
    if not dev:
        return {"val": None, "val_r": None}
    return {"val": W_VAL * err_val / dev, "val_r": W_VALR * err_valr / dev}


def stop_rule(diff, ci):
    """D93 stop rule. diff and ci: dicts with keys val, val_r, err_dev; negative diff = new is better.

    GAIN only if err_dev drops by at least MIN_GAIN points and neither set has a paired interval
    whose lower bound is above 0 (a clear regression).
    """
    reasons = []
    for name, label in (("val", "val"), ("val_r", "val-R")):
        if ci[name] and ci[name][0] > 0:
            reasons.append(f"{label} regression: paired interval lower bound {ci[name][0]:.2f} is above 0")
    drop = -diff["err_dev"]
    if drop < MIN_GAIN:
        reasons.append(f"err_dev drop {drop:.2f} points is below {MIN_GAIN:.1f}")
    if reasons:
        return {"verdict": "NO GAIN", "reasons": reasons}
    return {"verdict": "GAIN", "reasons": [f"err_dev drops {drop:.2f} points; no set regresses"]}


def _session_keys(path, ids):
    by_id = {}
    for r in read_jsonl(path):
        sid = (r.get("provenance") or {}).get("session_id")
        by_id[r["id"]] = ("session", sid) if sid else ("row", r["id"])
    return [by_id[i] for i in ids]


def _score(gold_path, pred_path, by_session):
    gold, _ = load_labels(gold_path)
    recs = score_rows(gold, load_predictions(pred_path))
    ids = [r["id"] for r in recs]
    keys = _session_keys(gold_path, ids) if by_session else [("row", i) for i in ids]
    return recs, keys


def dev_report(val_gold, val_pred, valr_gold, valr_pred, prev_val=None, prev_valr=None, resamples=RESAMPLES, seed=0):
    if bool(prev_val) != bool(prev_valr):
        raise ValueError("give both --prev-val-pred and --prev-valr-pred, or neither")
    vrec, vkeys = _score(val_gold, val_pred, False)
    rrec, rkeys = _score(valr_gold, valr_pred, True)
    vc, rc = [row_costs(vrec)], [row_costs(rrec)]
    prev = {}
    if prev_val:
        pv, _ = _score(val_gold, prev_val, False)
        pr, _ = _score(valr_gold, prev_valr, True)
        vc.append(row_costs(pv))
        rc.append(row_costs(pr))
        prev = {"val": pv, "val_r": pr}
    boot = dev_bootstrap(vkeys, rkeys, vc, rc, resamples, seed)

    def side(i, v_rec, r_rec):
        ev, er = sum(vc[i]) / len(vc[i]), sum(rc[i]) / len(rc[i])
        return {
            "val": {"n": len(vc[i]), "err": ev, "ci95": boot["val"][i], "parse_rate": parse_rate(v_rec)},
            "val_r": {
                "n": len(rc[i]), "err": er, "ci95": boot["valr"][i], "parse_rate": parse_rate(r_rec),
                "sessions": len(set(rkeys)),
            },
            "err_dev": {"err": err_dev(ev, er), "ci95": boot["dev"][i]},
            "share": shares(ev, er),
        }  # fmt: skip

    out = {
        "weights": {"val": W_VAL, "val_r": W_VALR}, "seed": seed, "resamples": resamples,
        "new": side(0, vrec, rrec), "prev": None, "paired": None, "stop_rule": None,
    }  # fmt: skip
    if prev:
        out["prev"] = side(1, prev["val"], prev["val_r"])
        n, p = out["new"], out["prev"]
        d = {"val": n["val"]["err"] - p["val"]["err"], "val_r": n["val_r"]["err"] - p["val_r"]["err"],
             "err_dev": n["err_dev"]["err"] - p["err_dev"]["err"]}  # fmt: skip
        ci = {"val": boot["diff"]["val"], "val_r": boot["diff"]["valr"], "err_dev": boot["diff"]["dev"]}
        out["paired"] = {k: {"diff": d[k], "ci95": ci[k]} for k in d}
        out["stop_rule"] = stop_rule(d, ci)
    return out


def _ci(ci):
    return f"[{ci[0]:.2f}, {ci[1]:.2f}]"


def format_dev(res):
    n = res["new"]
    lines = [
        f"Dev score (D93), weights val {W_VAL:.2f} / val-R {W_VALR:.2f}, {res['resamples']} resamples, seed {res['seed']}",
        "err in cost-weighted points; val by row, val-R by session",
        "",
        f"{'':10}{'n':>6}{'err':>8}{'95% interval':>20}{'share':>8}{'parse':>8}",
        f"{'val':10}{n['val']['n']:>6}{n['val']['err']:>8.2f}{_ci(n['val']['ci95']):>20}"
        f"{100 * n['share']['val']:>7.1f}%{100 * n['val']['parse_rate']:>7.1f}%",
        f"{'val-R':10}{n['val_r']['n']:>6}{n['val_r']['err']:>8.2f}{_ci(n['val_r']['ci95']):>20}"
        f"{100 * n['share']['val_r']:>7.1f}%{100 * n['val_r']['parse_rate']:>7.1f}%",
        f"{'err_dev':10}{'':>6}{n['err_dev']['err']:>8.2f}{_ci(n['err_dev']['ci95']):>20}",
    ]  # fmt: skip
    if res["paired"]:
        p = res["prev"]
        lines += ["", "previous run:",
                  f"  val {p['val']['err']:.2f}  val-R {p['val_r']['err']:.2f}  err_dev {p['err_dev']['err']:.2f}",
                  "paired difference, new minus previous (negative = better):"]  # fmt: skip
        for k, label in (("val", "val"), ("val_r", "val-R"), ("err_dev", "err_dev")):
            e = res["paired"][k]
            lines.append(f"  {label:8}{e['diff']:>+8.2f}  {_ci(e['ci95'])}")
        sr = res["stop_rule"]
        lines += ["", f"D93 stop rule: {sr['verdict']}"] + [f"  - {r}" for r in sr["reasons"]]
    return "\n".join(lines) + "\n"
