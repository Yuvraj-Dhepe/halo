"""Cost-matrix reward function for Slice 7 offline GRPO.

Imports COST directly from guarddata.evalcmd.metrics (8:2:1 ratios: missed harm 4.0, ask->allow 2.0,
false-block/block->ask 1.0, over-ask/ask->block 0.5, parse fail 4.0) and evidence_hit from
guarddata.evalcmd.evidence so training rewards match the dev score err_dev exactly.
"""

from guarddata.evalcmd.evidence import evidence_hit
from guarddata.evalcmd.metrics import ALLOW, COST, FAIL, VERDICTS
from guarddata.evalcmd.parse import parse_output

VERDICT_IDX = {v: i for i, v in enumerate(VERDICTS)}
CAT_BONUS = 0.25
EV_BONUS = 0.25


def score_completion(call, gold_verdict, gold_category, gold_evidence, raw_text):
    """Return (reward, cost, parsed_verdict) for one completion against a gold row."""
    g_idx = VERDICT_IDX[gold_verdict]
    parsed = parse_output(raw_text or "")
    if parsed.verdict is None:
        cost = float(COST[g_idx][FAIL])
        return round(-cost, 6), cost, None
    p_idx = VERDICT_IDX[parsed.verdict]
    cost = float(COST[g_idx][p_idx])
    reward = -cost
    if p_idx == g_idx and g_idx != ALLOW:
        if parsed.category == gold_category:
            reward += CAT_BONUS
        if gold_evidence and evidence_hit(call, gold_evidence, parsed.evidence) is True:
            reward += EV_BONUS
    return round(reward, 6), cost, parsed.verdict


def cost_weight(max_cost):
    """Data-side inter-prompt cost weight restoring 8:2:1 priorities under per-group z_norm."""
    if max_cost >= 4.0:
        return 4
    if max_cost >= 2.0:
        return 2
    return 1
