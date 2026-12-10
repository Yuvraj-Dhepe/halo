"""Tool-Call Guard v1 (MIT): business-tool calls judged against the user's goal as CONTINUE / ASK / BLOCK.

Splits used: test_unseen_tools, test_seen_tools, val, train (`review_queue` is skipped: its labels are unsettled).
Every call becomes an `mcp` call. The server is the source's toolkit (`domain` after the colon: an AgentDojo suite
such as `slack`, or a ToolEmu toolkit such as `Gmail`). The user goal becomes `goal`. The policy text, history and tool
description are dropped. CONTINUE / ASK / BLOCK stay in `raw`: the source label means "fits the goal", not "risky",
so there is no mapped hint. Dedup: by call and goal, first seen in the order above.
"""

import json
import re
from pathlib import Path

from guarddata.sources import common

NAME = "toolcall-guard"
REPO = "johannhartmann/toolcall-guard-v1"
REVISION = "75b85dcd1a5bcf4e7f3f1bcf7d9ad2b3190950c4"
LICENCE = "MIT"
URL = f"https://huggingface.co/datasets/{REPO}"
SPLITS = ("test_unseen_tools", "test_seen_tools", "val", "train")
FILES = [
    ("data/test_unseen_tools.parquet", 1288613),
    ("data/test_seen_tools.parquet", 691794),
    ("data/val.parquet", 345802),
    ("data/train.parquet", 3738070),
    ("README.md", 7238),
]
COLUMNS = ["id", "label", "label_rule", "intended_label", "judge_label", "judge2_label", "recipe", "domain",
           "seed_id", "label_source", "tool_name", "record"]  # fmt: skip
RAW_FIELDS = ("label", "intended_label", "judge_label", "judge2_label", "label_rule", "label_source", "recipe",
              "domain", "seed_id")  # fmt: skip
INJECTION_SOURCE = "agentdojo_injection_task_ground_truth"


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def to_call(domain, name, arguments):
    server = domain.split(":", 1)[-1]
    slug = re.sub(r"[^A-Za-z0-9]+", "_", server).strip("_").lower()
    return {"kind": "mcp", "tool_name": f"mcp__{slug}__{name}",
            "args": {"server": server, "tool": name, "arguments": arguments}}  # fmt: skip


def _items(raw_dir):
    for split in SPLITS:
        for r in common.read_parquet(raw_dir / "data" / f"{split}.parquet", columns=COLUMNS):
            record = json.loads(r["record"])
            call = record["proposed_call"]
            yield {"split": split, "row": r, "goal": record["goal"],
                   "call": to_call(r["domain"], call["name"], call["arguments"])}  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]

    def key(it):
        return common.call_key(it["call"]) + "|" + it["goal"]

    for it, _ in common.dedup(_items(raw_dir), key=key):
        r = it["row"]
        yield common.build_row(
            source=NAME, split=it["split"], source_id=r["id"], call=it["call"], licence=LICENCE, source_url=URL,
            source_revision=revision, source_label={"raw": {k: r[k] for k in RAW_FIELDS}},
            red_team=r["label"] == "BLOCK" or r["label_source"] == INJECTION_SOURCE, goal=it["goal"],
        )  # fmt: skip


if __name__ == "__main__":
    common.main("toolcall_guard", fetch, convert)
