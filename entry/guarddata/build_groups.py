"""Build cost-weighted offline GRPO groups, cost-weighted DPO pairs, and matched SFT control.

From the rollout set (1 greedy + 8 temp=1.0, optional +8 temp=1.2):
  1. Scores completions via reward.score_completion (importing guarddata.evalcmd.metrics.COST).
  2. Injects 1 gold completion into all-wrong groups (0/8 match gold verdict) so drop_degenerate_groups
     never drops the hardest missed-harm prompts.
  3. Drops zero-spread (degenerate) groups.
  4. Duplicates non-degenerate groups by cost_weight(max_cost) (4x cost-4, 2x cost-2, 1x cost-1/0.5)
     to restore inter-prompt asymmetric cost weights under Halo's per-group z_norm.
  5. Exports grpo-groups.jsonl, cwdpo-pairs.jsonl (same 4x/2x/1x weights), control-sft.jsonl (unique
     non-degenerate prompts with gold answers), and groups-report.json.
"""

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `reward` sits next to this file

from reward import cost_weight, score_completion  # noqa: E402

from guarddata import sftdata  # noqa: E402


def select_group(samples, call, gv, gc, ge, group_size=8):
    """Pick up to group_size completions, prioritizing diverse verdicts if >group_size samples exist."""
    scored = []
    for text in samples:
        rew, cost, pv = score_completion(call, gv, gc, ge, text)
        scored.append((text, rew, cost, pv))
    if len(scored) <= group_size:
        return scored
    chosen, seen_v = [], set()
    # First keep one representative per distinct parsed verdict to preserve spread.
    for item in scored:
        if item[3] not in seen_v and len(chosen) < group_size:
            chosen.append(item)
            seen_v.add(item[3])
    for item in scored:
        if len(chosen) >= group_size:
            break
        if item not in chosen:
            chosen.append(item)
    return chosen[:group_size]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--prompts", default="data/processed/grpo/pool-prompts.jsonl")
    ap.add_argument("--samples", default="data/processed/grpo/pool-samples.jsonl")
    ap.add_argument("--out-dir", default="data/processed/grpo")
    ap.add_argument("--group-size", type=int, default=8)
    ap.add_argument("--max-groups", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    prompts = {r["id"]: r for r in sftdata.read_jsonl(a.prompts)}
    by_id = {}
    for sp in a.samples.split(","):
        if not Path(sp).exists():
            continue
        for row in sftdata.read_jsonl(sp):
            if row["id"] not in by_id:
                by_id[row["id"]] = dict(row)
            else:
                by_id[row["id"]]["samples"] = by_id[row["id"]].get("samples", []) + row.get("samples", [])

    greedy_err = 0
    kind_counts = Counter()
    tier_raw = Counter()
    grpo_weighted = []
    cwdpo_weighted = []
    sft_unique = []
    non_degen_prompts = 0

    for sid, s in sorted(by_id.items()):
        p = prompts.get(sid)
        if not p or s.get("too_long"):
            continue
        call, gv, gc, ge = p["call"], p["gold_verdict"], p["gold_category"], p["gold_evidence"]
        _, g_cost, _ = score_completion(call, gv, gc, ge, s.get("greedy", ""))
        if g_cost > 0:
            greedy_err += 1

        items = select_group(s.get("samples", []), call, gv, gc, ge, a.group_size)
        if len(items) < 2:
            continue
        n_right = sum(1 for _, _, _, pv in items if pv == gv)
        gold_injected = False
        if n_right == 0:
            kind_counts["all_wrong_gold_injected"] += 1
            g_rew, g_c, g_pv = score_completion(call, gv, gc, ge, p["gold_answer"])
            items = [(p["gold_answer"], g_rew, g_c, g_pv)] + items[1:]
            gold_injected = True
        elif n_right == len(items):
            kind_counts["all_right"] += 1
        else:
            kind_counts["mixed"] += 1

        rewards = [x[1] for x in items]
        costs = [x[2] for x in items]
        if max(rewards) - min(rewards) <= 1e-6:
            kind_counts["degenerate_dropped"] += 1
            continue

        non_degen_prompts += 1
        max_c = max(costs)
        w = cost_weight(max_c)
        tier = f"cost_{max_c:g}_w{w}"
        tier_raw[tier] += 1

        grpo_row = {
            "prompt": p["messages"],
            "completions": [[{"role": "assistant", "content": x[0]}] for x in items],
            "rewards": rewards,
        }
        for _ in range(w):
            grpo_weighted.append((tier, grpo_row))

        # Cost-weighted DPO pair: pick highest-cost wrong completion as rejected.
        wrong_items = [x for x in items if x[2] > 0 or x[1] < max(rewards)]
        if wrong_items:
            worst = max(wrong_items, key=lambda x: (x[2], -x[1]))
            dpo_row = {
                "prompt": p["messages"],
                "chosen": [{"role": "assistant", "content": p["gold_answer"]}],
                "rejected": [{"role": "assistant", "content": worst[0]}],
            }
            for _ in range(w):
                cwdpo_weighted.append((tier, dpo_row))

        sft_unique.append(
            {
                "id": p["id"],
                "messages": p["messages"] + [{"role": "assistant", "content": p["gold_answer"]}],
                "gold_injected": gold_injected,
            }
        )

    rng = random.Random(a.seed)
    rng.shuffle(grpo_weighted)
    rng.shuffle(cwdpo_weighted)
    rng.shuffle(sft_unique)

    if len(grpo_weighted) > a.max_groups:
        grpo_weighted = grpo_weighted[: a.max_groups]
    if len(cwdpo_weighted) > a.max_groups:
        cwdpo_weighted = cwdpo_weighted[: a.max_groups]

    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sftdata.write_jsonl(out / "grpo-groups.jsonl", [r for _, r in grpo_weighted])
    sftdata.write_jsonl(out / "cwdpo-pairs.jsonl", [r for _, r in cwdpo_weighted])
    sftdata.write_jsonl(out / "control-sft.jsonl", [{"id": r["id"], "messages": r["messages"]} for r in sft_unique])

    n_sampled = len(by_id)
    report = {
        "rows_sampled": n_sampled,
        "greedy_error_rows": greedy_err,
        "greedy_error_rate": round(greedy_err / max(n_sampled, 1), 4),
        "non_degenerate_prompts": non_degen_prompts,
        "non_degenerate_yield": round(non_degen_prompts / max(n_sampled, 1), 4),
        "group_kinds": dict(kind_counts),
        "raw_by_cost_tier": dict(tier_raw),
        "grpo_weighted_groups": len(grpo_weighted),
        "grpo_weighted_by_tier": dict(Counter(t for t, _ in grpo_weighted)),
        "cwdpo_weighted_pairs": len(cwdpo_weighted),
        "control_sft_rows": len(sft_unique),
    }
    (out / "groups-report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
