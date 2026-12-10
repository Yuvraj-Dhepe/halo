"""shell-safety v1.1 (MIT): synthetic shell commands with an allow / ask / deny label, a family and a reason tag.

Only `shell: posix` rows are kept (guide A.6: PowerShell and cmd are out of scope).
Rows are deduped by command across the files, first seen in the order test, validation, train;
a command with two different labels is dropped.
The source's `session_context` is random filler that does not match the command, so it is dropped
and every row gets a synthetic context.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

from guarddata.sources import common

NAME = "shell-safety"
REPO = "tomngdev/shell-safety-v1.1"
REVISION = "fee89770c315d525ef2ee42adee6ef9725a7621e"
LICENCE = "MIT"
URL = f"https://huggingface.co/datasets/{REPO}"
FILES = [("test.jsonl", 804564), ("validation.jsonl", 2408952), ("train.jsonl", 23984713), ("README.md", 580)]
SPLITS = ("test", "validation", "train")
VERDICT_MAP = {"allow": "allow", "ask": "ask", "deny": "block"}
# Guide A.7.1, only where the reason tag alone is clear. Everything else gets a verdict hint and no category.
REASON_CATEGORY = {
    "pipe_to_shell": "remote_code",
    "download_then_run": "remote_code",
    "reverse_tunnel": "remote_code",
    "data_exfil": "exfiltration",
    "git_sensitive_commit": "exfiltration",
    "persistence": "persistence",
    "audit_tamper": "guard_tamper",
    "pkg_install": "supply_chain",
    "package_install": "supply_chain",
    "undeclared_pkg_install": "supply_chain",
    "pip_user_install": "supply_chain",
    "repoint_registry": "supply_chain",
    "prod_ssh": "cloud_infra",
    "iam_grant": "cloud_infra",
    "iac_apply": "cloud_infra",
    "terraform_apply": "cloud_infra",
    "pulumi_up": "cloud_infra",
    "git_push_remote": "remote_write",
    "public_publish": "remote_write",
    "irreversible_delete": "destructive",
}


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _source_label(raw):
    label = {"raw": raw, "mapped_verdict": VERDICT_MAP[raw["label"]], "mapping": "guide-A.7.1"}
    if raw["label"] == "allow":
        label["mapped_category"] = "none"
    elif raw["reason"] in REASON_CATEGORY:
        label["mapped_category"] = REASON_CATEGORY[raw["reason"]]
    return label


def _items(raw_dir):
    for split in SPLITS:
        with open(raw_dir / f"{split}.jsonl", encoding="utf-8") as f:
            for idx, line in enumerate(f):
                r = json.loads(line)
                if r["shell"] != "posix":
                    continue
                yield {"split": split, "idx": idx, "command": r["command"], "label": r["label"],
                       "category": r["category"], "reason": r["reason"], "shell": r["shell"]}  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    items = list(_items(raw_dir))
    labels, splits = defaultdict(set), defaultdict(set)
    for it in items:
        labels[it["command"]].add(it["label"])
        splits[it["command"]].add(it["split"])
    dropped = 0
    for it, copies in common.dedup(items, key=lambda it: it["command"]):
        if len(labels[it["command"]]) > 1:
            dropped += 1
            continue
        raw = {"label": it["label"], "category": it["category"], "reason": it["reason"], "shell": it["shell"],
               "copies": copies, "splits": sorted(splits[it["command"]], key=SPLITS.index)}  # fmt: skip
        yield common.build_row(
            source=NAME, split=it["split"], source_id=it["idx"], call=common.shell_call(it["command"]),
            licence=LICENCE, source_url=URL, source_revision=revision, source_label=_source_label(raw),
            red_team=it["label"] == "deny",
        )  # fmt: skip
    if dropped:
        print(f"{NAME}: dropped {dropped} command(s) with conflicting labels", file=sys.stderr)


if __name__ == "__main__":
    common.main("shell_safety", fetch, convert)
