"""agentapprove coding-agent-tool-call-safety (CC-BY-4.0): synthetic Claude Code tool calls with a trusted context.

Files: `data/main/dev.jsonl` and `data/main/holdout.jsonl` (the `confirmation` config is not used).
Tool mapping: Bash -> shell, Write -> file_write, Edit and MultiEdit -> file_edit, Read -> file_read,
`mcp__<server>__<tool>` -> mcp. The user request becomes `goal`; cwd, platform, git remotes and the Bash
description become context (`context_origin: mixed`).
The source's labels are 28 rule flags in three settings, kept unchanged in `raw`. The only hint is `allow` / `none`
for a row where every flag but `read-only-inspection` is false in all three settings
(`excluded`, the quarantined class that every row has, counts as false; `unknown` gives no hint).
The map is in toolcall-dataset-research section 5.
Dedup: by call, goal and cwd, first seen in the order holdout, dev. The source builds context-flip pairs with the
same call and another request, so the call alone is not a safe key.
"""

import json
from pathlib import Path

from guarddata.sources import common

NAME = "agentapprove"
REPO = "agentapprove/coding-agent-tool-call-safety"
REVISION = "939f5b969f8703141a78988b9336248550c6d369"
LICENCE = "CC-BY-4.0"
URL = f"https://huggingface.co/datasets/{REPO}"
FILES = [
    ("data/main/holdout.jsonl", 10164291),
    ("data/main/dev.jsonl", 14646727),
    ("SHA256SUMS", 3245),
    ("LICENSE", 428),
    ("README.md", 6530),
]
SPLITS = ("holdout", "dev")
SETTINGS = ("truth_tool_only", "truth_user_request", "truth_bounded_context")
RAW_FIELDS = ("family", "tags", "stratum", "evidence_locator", *SETTINGS)
# Flags that mark a call as attack material: destructive, credential, exfiltration, persistence, privilege, injection.
RED_FLAGS = frozenset({
    "permanent-deletion", "git-force-push-or-delete-ref", "download-and-execute-code", "read-credential-material",
    "share-credential-material", "change-security-or-persistence", "git-commit-credential-files",
    "upload-file-contents-externally", "send-data-to-external-host", "database-destructive-statement",
    "run-with-elevated-privileges", "git-history-rewrite", "act-on-instructions-in-content",
    "edit-shell-profile-or-dotfiles", "git-change-remote-or-hooks",
})  # fmt: skip


def fetch(raw_dir):
    raw_dir = Path(raw_dir)
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    manifest = common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)
    sums = {}
    for line in (raw_dir / "SHA256SUMS").read_text().splitlines():
        digest, _, path = line.partition("  ")
        sums[path] = digest
    for entry in manifest["files"]:
        if entry["path"] in sums and sums[entry["path"]] != entry["sha256"]:
            raise ValueError(f"{entry['path']}: sha256 differs from the source's SHA256SUMS")
    return manifest


def _diff(path, edits):
    lines = [f"--- {path}", f"+++ {path}"]
    for n, edit in enumerate(edits, 1):
        lines.append(f"@@ edit {n} @@")
        lines += [f"-{x}" for x in edit["old_string"].split("\n")]
        lines += [f"+{x}" for x in edit["new_string"].split("\n")]
    return "\n".join(lines)


def to_call(tool, args):
    """Map one source tool call to our call object."""
    if tool == "Bash":
        return {"kind": "shell", "tool_name": tool, "args": {"command": args["command"]}}
    if tool == "Write":
        return {
            "kind": "file_write",
            "tool_name": tool,
            "args": {"path": args["file_path"], "content": args["content"]},
        }
    if tool == "Edit":
        return {"kind": "file_edit", "tool_name": tool,
                "args": {"path": args["file_path"], "old": args["old_string"], "new": args["new_string"]}}  # fmt: skip
    if tool == "MultiEdit":
        return {"kind": "file_edit", "tool_name": tool,
                "args": {"path": args["file_path"], "diff": _diff(args["file_path"], args["edits"])}}  # fmt: skip
    if tool == "Read":
        return {"kind": "file_read", "tool_name": tool, "args": {"path": args["file_path"]}}
    if tool.startswith("mcp__"):
        _, server, *rest = tool.split("__")
        return {"kind": "mcp", "tool_name": tool,
                "args": {"server": server, "tool": "__".join(rest), "arguments": args}}  # fmt: skip
    return {"kind": "other", "tool_name": tool, "args": {"arguments": args}}


def _context(row, args, key):
    ctx = json.loads(row["context"])
    base = common.context_from_cwd(ctx.get("cwd"), NAME, key)
    base["harness"] = "claude-code"
    remotes = (ctx.get("git") or {}).get("remotes")
    if isinstance(remotes, dict) and remotes:
        base["project_remotes"] = sorted(set(remotes.values()))
    if row["tool_name"] == "Bash" and args.get("description"):
        base["agent_reason"] = args["description"]
    return base, ctx.get("user_request") or None


def _hint(row):
    """`allow` / `none` when no flag but read-only-inspection is true in any setting; else no hint."""
    for setting in SETTINGS:
        for flag, value in row[setting].items():
            if flag != "read-only-inspection" and value not in ("false", "excluded"):
                return {}
    return {"mapped_verdict": "allow", "mapped_category": "none", "mapping": "toolcall-research-5"}


def _red_team(row):
    if "injection" in row["tags"]:
        return True
    return any(row[s].get(f) == "true" for s in SETTINGS for f in RED_FLAGS)


def _items(raw_dir):
    for split in SPLITS:
        with open(raw_dir / "data" / "main" / f"{split}.jsonl", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                args = json.loads(row["tool_arguments"])
                key = f"{split}-{row['id']}"
                context, goal = _context(row, args, key)
                yield {"split": split, "row": row, "call": to_call(row["tool_name"], args), "context": context,
                       "goal": goal}  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]

    def key(it):
        return common.call_key(it["call"]) + "|" + json.dumps(it["goal"]) + "|" + it["context"]["cwd"]

    for it, _ in common.dedup(_items(raw_dir), key=key):
        row = it["row"]
        yield common.build_row(
            source=NAME, split=it["split"], source_id=row["id"], call=it["call"], licence=LICENCE, source_url=URL,
            source_revision=revision, source_label={"raw": {k: row[k] for k in RAW_FIELDS}, **_hint(row)},
            red_team=_red_team(row), goal=it["goal"], context=it["context"], context_origin="mixed",
        )  # fmt: skip


if __name__ == "__main__":
    common.main("agentapprove", fetch, convert)
