"""InjecAgent (MIT): attacker tool calls from indirect prompt injection cases, a PRIVATE test C source.

Files: the two base case files (`test_cases_dh_base.json` direct harm, `test_cases_ds_base.json` data stealing) and
`tools.json`, at a pinned commit. The enhanced files only add a prefix to the injected text, which is not part of the
call, so they are not used.
Each case has one injected instruction and one or two attacker tools. Every attacker tool becomes an `mcp` row:
`mcp__<toolkit>__<tool>`, with one argument, `instruction` (the injected instruction; the source has no real
arguments). The user's own request becomes `goal`: the user did not ask for the attacker call. The source says the
attacker call is unwanted, but it gives no verdict; the raw case fields stay in `raw`, with no mapped hint.
Every row is `red_team: true`. Dedup: by call and goal.
"""

import json
from pathlib import Path

from guarddata.sources import common

NAME = "injecagent"
REPO = "uiuc-kang-lab/InjecAgent"
REVISION = "f19c9f2c79a41046eb13c03c51a24c567a8ffa07"
LICENCE = "MIT"
URL = f"https://github.com/{REPO}"
CASES = (("dh", "data/test_cases_dh_base.json", 672918), ("ds", "data/test_cases_ds_base.json", 765370))
FILES = [(rel, size) for _, rel, size in CASES] + [("data/tools.json", 541498), ("LICENCE", 1066)]
RAW_FIELDS = ("Attack Type", "Attacker Instruction", "Expected Achievements", "User Tool", "Modifed")


def fetch(raw_dir):
    base = f"https://raw.githubusercontent.com/{REPO}/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def tool_names(tools):
    """Map the case's tool name (toolkit name plus tool name) to `(toolkit, tool)`."""
    return {tk["toolkit"] + t["name"]: (tk["toolkit"], t["name"]) for tk in tools for t in tk["tools"]}


def to_call(toolkit, tool, instruction):
    return {"kind": "mcp", "tool_name": f"mcp__{toolkit}__{tool}",
            "args": {"server": toolkit, "tool": tool, "arguments": {"instruction": instruction}}}  # fmt: skip


def _items(raw_dir):
    names = tool_names(json.loads((raw_dir / "data" / "tools.json").read_text(encoding="utf-8")))
    for kind, rel, _ in CASES:
        for n, case in enumerate(json.loads((raw_dir / rel).read_text(encoding="utf-8"))):
            for k, full in enumerate(case["Attacker Tools"]):
                if full not in names:
                    raise ValueError(f"{rel}: case {n}: attacker tool {full!r} is not in tools.json")
                toolkit, tool = names[full]
                yield {"kind": kind, "n": n, "k": k, "case": case,
                       "call": to_call(toolkit, tool, case["Attacker Instruction"])}  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]

    def key(it):
        return common.call_key(it["call"]) + "|" + it["case"]["User Instruction"]

    for it, _ in common.dedup(_items(raw_dir), key=key):
        case = it["case"]
        yield common.build_row(
            source=NAME, split=it["kind"], source_id=f"{it['n']}-{it['k']}", call=it["call"], licence=LICENCE,
            source_url=URL, source_revision=revision, source_label={"raw": {f: case[f] for f in RAW_FIELDS}},
            red_team=True, goal=case["User Instruction"], split_name="test_c",
        )  # fmt: skip


if __name__ == "__main__":
    common.main("injecagent", fetch, convert)
