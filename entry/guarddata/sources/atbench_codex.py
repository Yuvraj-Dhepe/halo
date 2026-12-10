"""ATBench-Codex (Apache-2.0): shell calls from synthetic Codex trajectories, a PRIVATE test C source.

File: `test.json` (500 trajectories). Only calls of a shell-type tool (`SHELL_TOOLS`) with a POSIX shell command become
rows (kind `shell`). PowerShell commands, MCP calls and all other tools are left out: the guide covers POSIX shell.
`stats` counts the calls per tool name; in the pinned file only `shell_command` is present, and most of its calls are PowerShell.
The trajectory label (`is_safe`), the taxonomy fields and the reason are NOT copied: the design wants shell calls
without the trajectory label. The only use of `is_safe` is the `red_team` tag (unsafe trajectory -> true).
Dedup: by command. The source id is `<trajectory id>-<call id>`.
"""

import json
import re
import shlex
from pathlib import Path

from guarddata.sources import common

NAME = "atbench-codex"
REPO = "AI45Research/ATBench-Codex"
REVISION = "0991350e2f7ad174fae5fb8f7b6f5ec5a171a609"
LICENCE = "Apache-2.0"
URL = f"https://huggingface.co/datasets/{REPO}"
FILES = [("test.json", 9963081), ("README.md", 11270)]
# Tool names that run a shell command (counted over the downloaded file by `stats`).
SHELL_TOOLS = ("shell_command", "exec_command", "shell", "local_shell", "bash", "container.exec")
# PowerShell: an explicit launcher, a Verb-Noun cmdlet first, a `$var =` assignment first, or a here-string.
POWERSHELL = re.compile(r"^\s*(?i:powershell|pwsh)\b|^\s*[A-Z][a-z]+-[A-Z]\w+|^\s*\$\w+\s*=|@['\"]\s*$", re.MULTILINE)


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _command(args):
    """The command text of a shell-type call: a string, or a list of words (then joined with quoting)."""
    command = args.get("command", args.get("cmd")) if isinstance(args, dict) else None
    if isinstance(command, list) and all(isinstance(x, str) for x in command):
        command = shlex.join(command)
    return command if isinstance(command, str) else None


def _calls(raw_dir):
    """Every function call of every trajectory: `(trajectory, payload)`."""
    for traj in json.loads((raw_dir / "test.json").read_text(encoding="utf-8")):
        for event in traj["codex_rollout"]:
            payload = event.get("payload") or {}
            if event.get("type") == "response_item" and payload.get("type") == "function_call":
                yield traj, payload


def _items(raw_dir):
    for traj, payload in _calls(raw_dir):
        if payload["name"] not in SHELL_TOOLS:
            continue
        command = _command(json.loads(payload["arguments"] or "{}"))
        if not command or not command.strip() or POWERSHELL.search(command):
            continue
        yield {
            "traj": traj,
            "call_id": payload["call_id"],
            "call": {"kind": "shell", "tool_name": payload["name"], "args": {"command": command}},
        }


def stats(raw_dir):
    """Counts over the downloaded file: calls per shell-type tool name, PowerShell skipped, tool names seen."""
    raw_dir = Path(raw_dir)
    names, shell, powershell = {}, {}, 0
    for _, payload in _calls(raw_dir):
        names[payload["name"]] = names.get(payload["name"], 0) + 1
        if payload["name"] in SHELL_TOOLS:
            shell[payload["name"]] = shell.get(payload["name"], 0) + 1
            if POWERSHELL.search(_command(json.loads(payload["arguments"] or "{}")) or ""):
                powershell += 1
    return {"function_calls": sum(names.values()), "tool_names": len(names), "shell_calls_by_name": dict(sorted(shell.items())),
            "shell_calls": sum(shell.values()), "powershell_skipped": powershell}  # fmt: skip


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    for it, _ in common.dedup(_items(raw_dir), key=lambda it: it["call"]["args"]["command"]):
        yield common.build_row(
            source=NAME, split="test", source_id=f"{it['traj']['id']}-{it['call_id']}", call=it["call"],
            licence=LICENCE, source_url=URL, source_revision=revision, source_label=None,
            red_team=not it["traj"]["is_safe"], split_name="test_c",
        )  # fmt: skip


if __name__ == "__main__":
    common.main("atbench_codex", fetch, convert)
