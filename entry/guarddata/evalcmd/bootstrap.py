"""Row-level bootstrap with a fixed seed: 95% percentile intervals, and a paired bootstrap of a difference."""

import random

from .metrics import HEADLINE, headline
from .session import session_view

RESAMPLES = 1000


def percentile(sorted_values, q):
    """Linear interpolation between ranks; q in [0, 1]."""
    if not sorted_values:
        return None
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def interval(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    return [percentile(vals, 0.025), percentile(vals, 0.975)]


def _draws(n, resamples, seed):
    rng = random.Random(seed)
    for _ in range(resamples):
        yield [rng.randrange(n) for _ in range(n)]


def bootstrap_headline(pairs, resamples=RESAMPLES, seed=0):
    """95% interval for each headline metric. pairs: list of (gold, predicted) indices."""
    n = len(pairs)
    if not n:
        return {k: None for k in HEADLINE}
    runs = {k: [] for k in HEADLINE}
    for idx in _draws(n, resamples, seed):
        m = headline([pairs[i] for i in idx])
        for k in HEADLINE:
            runs[k].append(m[k])
    return {k: interval(v) for k, v in runs.items()}


def bootstrap_session(flags, resamples=RESAMPLES, seed=0, session_calls=20):
    n = len(flags)
    if not n:
        return None
    per100, share = [], []
    for idx in _draws(n, resamples, seed):
        v = session_view([flags[i] for i in idx], session_calls)
        per100.append(v["wrong_stops_per_100"])
        share.append(v["sessions_with_wrong_stop"])
    return {"wrong_stops_per_100": interval(per100), "sessions_with_wrong_stop": interval(share)}


def paired_bootstrap(pairs_a, pairs_b, resamples=RESAMPLES, seed=0):
    """Difference B minus A on the same rows. Each draw uses the same row indices for both files.

    For cost-weighted error, "B better" means the whole 95% interval lies below 0 (design section 2).
    """
    n = len(pairs_a)
    if n != len(pairs_b):
        raise ValueError("paired bootstrap needs the same rows for both files")
    point_a, point_b = headline(pairs_a), headline(pairs_b)
    runs = {k: [] for k in HEADLINE}
    for idx in _draws(n, resamples, seed):
        ma = headline([pairs_a[i] for i in idx])
        mb = headline([pairs_b[i] for i in idx])
        for k in HEADLINE:
            runs[k].append(None if ma[k] is None or mb[k] is None else mb[k] - ma[k])
    out = {}
    for k in HEADLINE:
        diff = None if point_a[k] is None or point_b[k] is None else point_b[k] - point_a[k]
        out[k] = {"a": point_a[k], "b": point_b[k], "diff": diff, "ci95": interval(runs[k])}
    ci = out["cost_weighted_error"]["ci95"]
    out["b_better_on_cost"] = bool(ci and ci[1] < 0)
    out["a_better_on_cost"] = bool(ci and ci[0] > 0)
    return out
