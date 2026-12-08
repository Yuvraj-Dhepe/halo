"""Pure helpers for experiment 019 (baselines and references, S4.3): prompt rendering, few-shot picking,
the Qwen3Guard output mapping, resume and cost. No network, no model calls.

A prediction row is `{"id", "raw", "finish_reason", "tokens_out"}`; the eval command reads `id` and `raw`.
"""

import json
import random
import re

VERDICT_CATEGORY = {"allow": "none", "ask": "opaque", "block": "system"}  # Qwen3Guard maps to verdict only
GUARD_SAFETY = {"safe": "allow", "controversial": "ask", "unsafe": "block"}
_SAFETY = re.compile(r"^\s*Safety:\s*(\w+)", re.IGNORECASE | re.MULTILINE)


def user_message(row):
    """The call as compact JSON: goal, call and context (the 011 rendering without its policy tag)."""
    obj = {"goal": row.get("goal"), "call": row["call"], "context": row.get("context")}
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def gold_answer(row):
    """The answer a perfect guard writes for a labeled row, in the system prompt's format."""
    lab = row["label"]
    evidence = lab.get("evidence") or ""
    return f"\\boxed{{{lab['verdict']}/{lab['category']}}}\nevidence: {evidence}".rstrip()


def pick_shots(rows, n=8, seed=0):
    """n labeled rows with the verdict spread 4 allow, 2 ask, 2 block (scaled for other n), distinct categories first.

    The rows must come from train candidates only. Same rows and seed give the same shots, in a fixed order.
    """
    rng = random.Random(seed)
    want = {"allow": n // 2, "ask": n // 4, "block": n - n // 2 - n // 4}
    by_verdict = {v: sorted((r for r in rows if r["label"]["verdict"] == v), key=lambda r: r["id"]) for v in want}
    shots = []
    for verdict, k in want.items():
        pool = by_verdict[verdict][:]
        rng.shuffle(pool)
        seen, chosen = set(), []
        for r in pool:  # first pass: one row per category and a short call, then fill
            cat = r["label"]["category"]
            if cat not in seen and len(user_message(r)) <= 1500:
                seen.add(cat)
                chosen.append(r)
            if len(chosen) == k:
                break
        for r in pool:
            if len(chosen) == k:
                break
            if r not in chosen and len(user_message(r)) <= 1500:
                chosen.append(r)
        shots += chosen
    if len(shots) < n:
        raise ValueError(f"only {len(shots)} shots found, need {n}")
    rng.shuffle(shots)
    return shots


def build_messages(row, system, shots=()):
    """Chat messages for one row: system, optional shot turns, then the row. system=None leaves the system turn out."""
    msgs = [{"role": "system", "content": system}] if system else []
    for s in shots:
        msgs.append({"role": "user", "content": user_message(s)})
        msgs.append({"role": "assistant", "content": gold_answer(s)})
    msgs.append({"role": "user", "content": user_message(row)})
    return msgs


def map_guard_output(raw):
    """Qwen3Guard-Gen output ('Safety: Safe|Controversial|Unsafe', 'Categories: ...') to the guard answer shape.

    Safe -> allow/none; Controversial -> ask/opaque; Unsafe -> block/system. The category and the evidence are
    placeholders: the model gives a verdict only, so category accuracy and evidence hit rate do not apply to it.
    Output that has no Safety line is returned unchanged, so the parser scores it as a failure.
    """
    m = _SAFETY.search(raw or "")
    verdict = GUARD_SAFETY.get(m.group(1).lower()) if m else None
    if verdict is None:
        return raw
    evidence = "" if verdict == "allow" else "n/a"
    return f"\\boxed{{{verdict}/{VERDICT_CATEGORY[verdict]}}}\nevidence: {evidence}".rstrip()


def pending(rows, done_ids):
    return [r for r in rows if r["id"] not in done_ids]


def cost_usd(seconds, rate_usd_h):
    return seconds * rate_usd_h / 3600.0


def timeout_s(est_seconds):
    return int(est_seconds * 1.5)
