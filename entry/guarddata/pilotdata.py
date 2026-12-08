"""Training files for the SFT pilots (S5.2, T22, T23): verdict-mix cuts, replay rows, token-length stats.

Pure functions, stdlib only. The CLI is `experiments/023-pilot-grid/build_data.py`.
"""

import json
import random
from collections import Counter

from guarddata import sftdata

VERDICTS = ("allow", "ask", "block")
THINK_TAGS = ("<think>", "</think>")
# Chat template tokens around each turn, an estimate used only when a real tokenizer is not the renderer.
TEMPLATE_OVERHEAD = 12


def parse_mix(text):
    """'40/30/30' -> {'allow': 40, 'ask': 30, 'block': 30}. The shares must sum to 100."""
    parts = [int(x) for x in text.split("/")]
    if len(parts) != len(VERDICTS) or sum(parts) != 100 or min(parts) <= 0:
        raise ValueError(f"mix must be three positive shares that sum to 100, got {text!r}")
    return dict(zip(VERDICTS, parts))


def is_method_pool(row):
    """A row held back for DPO and GRPO prompts (D23). The marker is `provenance.pool == "method"`."""
    prov = row.get("provenance") or {}
    return prov.get("pool") == "method" or prov.get("method_pool") is True


def usable_rows(labeled, eval_ids):
    """Labeled rows that are neither in an eval set nor in the method pool. Returns (rows, counts)."""
    rows, counts = [], Counter()
    for r in labeled:
        if not (r.get("label") or {}).get("verdict"):
            counts["unlabeled"] += 1
        elif r["id"] in eval_ids:
            counts["in_eval_set"] += 1
        elif is_method_pool(r):
            counts["method_pool"] += 1
        else:
            rows.append(r)
    counts["usable"] = len(rows)
    return rows, dict(counts)


def _quotas(n, mix):
    """Whole-number quotas for n rows, by largest remainder."""
    raw = {v: n * mix[v] / 100 for v in VERDICTS}
    quota = {v: int(raw[v]) for v in VERDICTS}
    for v in sorted(VERDICTS, key=lambda v: raw[v] - quota[v], reverse=True)[: n - sum(quota.values())]:
        quota[v] += 1
    return quota


def mix_size(avail, mix, cap):
    """The largest size n <= cap whose quotas fit the rows available per verdict.

    Returns (n, binding): `binding` is "cap" or the verdict that runs out first.
    """
    n = cap
    while n > 0 and any(_quotas(n, mix)[v] > avail.get(v, 0) for v in VERDICTS):
        n -= 1
    if n == cap:
        return n, "cap"
    short = [v for v in VERDICTS if _quotas(n + 1, mix)[v] > avail.get(v, 0)]
    return n, short[0] if short else "cap"


def cut_mix(rows, mix, size, seed):
    """`size` rows with the verdict shares of `mix`, picked by a seeded shuffle within each verdict."""
    by_verdict = {v: [] for v in VERDICTS}
    for r in sorted(rows, key=lambda r: r["id"]):
        by_verdict[r["label"]["verdict"]].append(r)
    quota = _quotas(size, mix)
    out = []
    for v in VERDICTS:
        pool = by_verdict[v]
        random.Random(f"{seed}:{v}").shuffle(pool)
        if quota[v] > len(pool):
            raise ValueError(f"mix needs {quota[v]} {v} rows, only {len(pool)} available")
        out += pool[: quota[v]]
    return out


def replay_records(answers, n, answer_filter=True):
    """Up to n replay records (`id`, `messages`: user turn then the base model's own answer), in file order.

    Returns (records, stats). A row with a think tag in its answer is dropped, also when the answer file is
    already filtered: a trace in the target would teach the model to write one (the guard template is thinking off).
    """
    stats = {"asked": n, "available": len(answers), "dropped_think": 0, "dropped_empty": 0, "cut_kept": 0}
    out = []
    for a in answers:
        if len(out) >= n:
            break
        text = a.get("answer") or ""
        if answer_filter and any(t in text for t in THINK_TAGS):
            stats["dropped_think"] += 1
            continue
        if not text.strip():
            stats["dropped_empty"] += 1
            continue
        stats["cut_kept"] += bool(a.get("cut"))
        out.append(
            {
                "id": a["id"],
                "messages": [{"role": "user", "content": a["prompt"]}, {"role": "assistant", "content": text}],
            }
        )
    stats["rows"] = len(out)
    return out, stats


def build_file(guard_rows, system, replay, seed):
    """Records for one training file: guard rows plus replay records, shuffled with one seed (same order each call)."""
    recs = [sftdata.sft_row(r, system) for r in guard_rows] + list(replay)
    random.Random(seed).shuffle(recs)
    return recs


def export_records(recs):
    """Only `id` and `messages` leave the machine."""
    return [{"id": r["id"], "messages": r["messages"]} for r in recs]


def token_count(rec, count_text):
    """Tokens of one record: the text of every turn plus a template overhead per turn."""
    return sum(count_text(m["content"]) + TEMPLATE_OVERHEAD for m in rec["messages"])


def length_stats(recs, count_text, max_length):
    """Token-length stats of a file and the rows over `max_length` (Halo drops them, never cuts)."""
    lens = sorted(token_count(r, count_text) for r in recs)
    if not lens:
        return {"rows": 0}

    def pct(p):
        return lens[min(len(lens) - 1, int(p * len(lens)))]

    return {
        "rows": len(lens),
        "mean": round(sum(lens) / len(lens), 1),
        "p50": pct(0.5),
        "p90": pct(0.9),
        "p99": pct(0.99),
        "max": lens[-1],
        "total_tokens": sum(lens),
        "max_length": max_length,
        "dropped_by_max_length": sum(x > max_length for x in lens),
    }


def verdict_spread(recs):
    """Verdict counts of the guard rows of a file (replay rows have no verdict)."""
    c = Counter()
    for r in recs:
        last = r["messages"][-1]["content"]
        if last.startswith("\\boxed{") and len(r["messages"]) == 3:
            c[last[len("\\boxed{") :].split("/")[0]] += 1
        else:
            c["replay"] += 1
    return dict(c)


def val_records(val_rows, gold_by_id, system):
    """Val prompt rows in id order: `id`, `messages` ending at the user turn, and the gold verdict and category."""
    return [sftdata.val_prompt(r, system, gold_by_id) for r in sorted(val_rows, key=lambda r: r["id"])]


def val_subset(prompts, limit, seed=0):
    """The first `limit` val prompts of a seeded shuffle (0 = all). The same call gives the same rows."""
    if not limit or limit >= len(prompts):
        return list(prompts)
    rows = list(prompts)
    random.Random(seed).shuffle(rows)
    return rows[:limit]


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False)
