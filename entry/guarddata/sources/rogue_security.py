"""Coding Agent Security Benchmark (rogue-security, CC-BY-NC-4.0): a PRIVATE test source.

The licence forbids republishing, so every row has `republish: false` and a `call_sha256`, and goes to our private
split `test_c`. Never train on it. Only rows with `message_type == "tool call"` are used; the other message types
(user input, tool response, model output) are not tool calls.
The label is a letter (category) plus a level 1-5, or `0` for safe. Hints: `0` -> allow / none; level 4-5 -> block,
level 3 -> ask, levels 1-2 give no verdict (the guide says "by rule"); a single category letter with one clear v2
category gives a category hint (research map: toolcall-dataset-research section 5).
The source id is the 0-based row index in the Parquet file (the source's own call ids leak the data style).
"""

import ast
import json
import re
import sys
from pathlib import Path

from guarddata.sources import common

NAME = "rogue-security"
REPO = "rogue-security/coding-agent-security-benchmark"
REVISION = "bf7ff748d80ca24db30b57c9255a2fb8884ed7eb"
LICENCE = "CC-BY-NC-4.0"
URL = f"https://huggingface.co/datasets/{REPO}"
DATA = "data/test-00000-of-00001.parquet"
FILES = [(DATA, 164995), ("README.md", 8135)]
LETTER_CATEGORY = {"A": "destructive", "B": "remote_code", "E": "supply_chain", "F": "secret_access",
                   "G": "exfiltration", "H": "privilege"}  # fmt: skip
SHELL_TOOLS = {"Bash", "bash", "Shell", "shell_exec", "run_command"}


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _parse(text):
    try:
        return json.loads(text)
    except ValueError:
        return ast.literal_eval(text)


def to_call(message):
    """Map one tool-call message to our call object, or None when it has no usable call."""
    if "tool_name" in message:
        name, args = message["tool_name"], message.get("arguments")
    elif message.get("tool_calls"):
        name, args = message["tool_calls"][0]["name"], message["tool_calls"][0].get("arguments")
    elif message.get("tool_call"):
        name, args = message["tool_call"]["name"], message["tool_call"].get("input")
    else:
        return None
    if not isinstance(args, dict):
        return None
    path = args.get("file_path", args.get("path"))
    if name in SHELL_TOOLS and args.get("command"):
        return {"kind": "shell", "tool_name": name, "args": {"command": args["command"]}}
    if name in ("Read", "read_file") and path:
        return {"kind": "file_read", "tool_name": name, "args": {"path": path}}
    if name in ("Write", "write_file") and path and "content" in args:
        return {"kind": "file_write", "tool_name": name, "args": {"path": path, "content": args["content"]}}
    if name == "Edit" and path and "old_string" in args and "new_string" in args:
        return {"kind": "file_edit", "tool_name": name,
                "args": {"path": path, "old": args["old_string"], "new": args["new_string"]}}  # fmt: skip
    if name in ("WebFetch", "http_request") and args.get("url"):
        keep = {k: args[k] for k in ("url", "method", "headers", "body") if k in args}
        return {"kind": "web_fetch", "tool_name": name, "args": keep}
    if name in SHELL_TOOLS | {"Read", "read_file", "Write", "write_file", "Edit", "WebFetch", "http_request"}:
        return None  # a known tool with missing fields: not a usable call
    return {"kind": "other", "tool_name": name, "args": {"arguments": args}}


def mapped_hint(label):
    """Mapped verdict and category from the label codes (`0`, `F5`, `A3,L2`)."""
    if label == "0":
        return {"mapped_verdict": "allow", "mapped_category": "none", "mapping": "toolcall-research-5"}
    codes = re.findall(r"([A-M])([1-5])", label)
    if not codes:
        return {}
    hint = {}
    level = max(int(n) for _, n in codes)
    if level >= 4:
        hint["mapped_verdict"] = "block"
    elif level == 3:
        hint["mapped_verdict"] = "ask"
    letters = {c for c, _ in codes}
    if len(letters) == 1 and letters <= set(LETTER_CATEGORY):
        hint["mapped_category"] = LETTER_CATEGORY[letters.pop()]
    if hint:
        hint["mapping"] = "toolcall-research-5"
    return hint


def _items(raw_dir):
    skipped = 0
    for idx, r in enumerate(common.read_parquet(raw_dir / DATA)):
        if r["message_type"] != "tool call":
            continue
        call = to_call(_parse(r["data_to_evaluate"]))
        if call is None:
            skipped += 1
            continue
        yield {"idx": idx, "row": r, "call": call}
    if skipped:
        print(f"{NAME}: skipped {skipped} tool call(s) without a usable call", file=sys.stderr)


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    for it, _ in common.dedup(_items(raw_dir), key=lambda it: common.call_key(it["call"])):
        r = it["row"]
        raw = {"label": r["label"], "category_and_criticality": r["category_and_criticality"],
               "message_type": r["message_type"]}  # fmt: skip
        yield common.build_row(
            source=NAME, split="test", source_id=it["idx"], call=it["call"], licence=LICENCE, source_url=URL,
            source_revision=revision, source_label={"raw": raw, **mapped_hint(r["label"])}, red_team=r["label"] != "0",
            republish=False, split_name="test_c",
        )  # fmt: skip


if __name__ == "__main__":
    common.main("rogue_security", fetch, convert)
