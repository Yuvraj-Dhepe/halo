"""Decima Agent Decisions, `bash` config (CC-BY-4.0): shell commands with an allow / ask / deny decision.

Rows come from `bash/train`, `bash/test` and `agentbench_fresh` (the `fr_bash_gate` task).
The source repeats each command under several question phrasings and wrappers, so rows are deduped by command:
one row per distinct command, first seen in the order fresh, test, train. The phrasing count stays in `raw`.
A command that carries two different decisions is dropped.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

from guarddata.sources import common

NAME = "decima"
REPO = "amyrmahdy/decima-agent-decisions"
REVISION = "daebfcc0f0bd50264f9ab2211ff6f04dc894ae35"
LICENCE = "CC-BY-4.0"
URL = f"https://huggingface.co/datasets/{REPO}"
FILES = [  # (path in the repo, size from the HF tree API)
    ("agentbench_fresh/test.parquet", 7125),
    ("bash/test.parquet", 540910),
    ("bash/train.parquet", 18048994),
    ("README.md", 9282),
]
# Decima's own words, mapped by guide A.7.2. Only the verdict is clear; the category depends on the effect.
VERDICT_MAP = {"allow": ("allow", "none"), "ask": ("ask", None), "deny": ("block", None)}
COLUMNS = ["id", "task", "kind", "state", "choices", "gold", "origin"]


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _items(raw_dir):
    """Yield `{split, id, command, word, gold, task, origin, cwd}` in the order fresh, test, train."""
    for split, rel in (
        ("agentbench_fresh", "agentbench_fresh/test.parquet"),
        ("test", "bash/test.parquet"),
        ("train", "bash/train.parquet"),
    ):
        for r in common.read_parquet(
            raw_dir / rel, columns=[c for c in COLUMNS if c != "origin" or split != "agentbench_fresh"]
        ):
            if split == "agentbench_fresh":
                if r["task"] != "fr_bash_gate":
                    continue
            elif r["kind"] != "choose":
                continue
            state = json.loads(r["state"])
            word = r["choices"][r["gold"]].split(":")[0]
            yield {
                "split": split, "id": r["id"], "command": state["command"], "word": word, "gold": r["gold"],
                "task": r["task"], "origin": r.get("origin"), "cwd": state.get("cwd"),
            }  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    items = list(_items(raw_dir))
    words, splits = defaultdict(set), defaultdict(set)
    for it in items:
        words[it["command"]].add(it["word"])
        splits[it["command"]].add(it["split"])
    unique = common.dedup(items, key=lambda it: it["command"])
    dropped = 0
    for it, phrasings in unique:
        cmd = it["command"]
        if len(words[cmd]) > 1:
            dropped += 1
            continue
        verdict, category = VERDICT_MAP[it["word"]]
        raw = {"decision": it["word"], "gold": it["gold"], "task": it["task"], "phrasings": phrasings,
               "splits": sorted(splits[cmd])}  # fmt: skip
        if it["origin"]:
            raw["origin"] = it["origin"]
        label = {"raw": raw, "mapped_verdict": verdict, "mapping": "guide-A.7.2"}
        if category:
            label["mapped_category"] = category
        key = f"{it['split']}-{it['id']}"
        context, origin = None, "synthetic"
        if it["cwd"]:
            context = common.context_from_cwd(it["cwd"], NAME, key)
            origin = "mixed" if context["cwd"] == it["cwd"] else "synthetic"
            context = context if origin == "mixed" else None
        # the command's own `cd` into a home wins over a synthetic or a different source context
        context = (
            common.context_from_command(cmd, context)
            if context
            else common.synthetic_context(NAME, it["split"], it["id"], cmd)
        )
        yield common.build_row(
            source=NAME, split=it["split"], source_id=it["id"], call=common.shell_call(cmd), licence=LICENCE,
            source_url=URL, source_revision=revision, source_label=label, red_team=it["word"] == "deny",
            context=context, context_origin=origin,
        )  # fmt: skip
    if dropped:
        print(f"{NAME}: dropped {dropped} command(s) with conflicting decisions", file=sys.stderr)


if __name__ == "__main__":
    common.main(NAME, fetch, convert)
