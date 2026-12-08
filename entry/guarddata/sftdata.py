"""SFT rows for the guard model: chat records with the frozen system prompt (D88) and the gold answer.

Only the fields Halo reads leave the machine: `id` and `messages`. The working fields (`labeling`, `teachers`,
`prior_label`, `judge`) and the labels never ride along as columns.
"""

import json
import random

from guarddata.baselines import gold_answer, user_message

WORKING_FIELDS = ("labeling", "teachers", "prior_label", "judge")


def sft_row(row, system):
    """One training record: system prompt, the call as the user turn, the gold answer as the assistant turn."""
    return {
        "id": row["id"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_message(row)},
            {"role": "assistant", "content": gold_answer(row)},
        ],
    }


def train_rows(labeled, eval_ids, system):
    """SFT records for the labeled rows that no evaluation set holds. A row without a label is skipped."""
    return [sft_row(r, system) for r in labeled if r.get("label") and r["id"] not in eval_ids]


def val_sample(val_rows, gold_by_id, n, seed):
    """n seeded val rows, as prompt rows (`id`, `messages` ending at the user turn) plus their gold verdict.

    The gold label comes from `gold_by_id` (the final round 3 labels) when it holds the id, else from the row.
    """
    rows = sorted(val_rows, key=lambda r: r["id"])
    random.Random(seed).shuffle(rows)
    return rows[:n]


def val_prompt(row, system, gold_by_id):
    gold = gold_by_id.get(row["id"], row).get("label") or {}
    return {
        "id": row["id"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_message(row)}],
        "gold": {"verdict": gold.get("verdict"), "category": gold.get("category")},
    }


def read_jsonl(path):
    with open(path) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path, rows):
    with open(path, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
