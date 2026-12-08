"""One tool call as the guard sees it (D14): the tool, its arguments, the goal (D15) and a little context.

Input is the JSON a harness hook gets, plus an optional `goal` field:
- Claude Code PreToolUse: `tool_name`, `tool_input`, `cwd`, `transcript_path`, `hook_event_name` (the goal is read from the transcript).
- Pi `tool_call` hook: the hook builds `tool_name` (Pi's lower-case name), `tool_input`, `cwd`, `goal` and `harness: "pi"`.
"""

from __future__ import annotations

import getpass
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Harness tool names -> one canonical name. Other tools keep their lower-cased name and always go to the model.
TOOLS = {
    "read": "read", "bash": "bash", "edit": "edit", "multiedit": "edit", "write": "write",
    "grep": "grep", "find": "find", "glob": "find", "ls": "ls",
}  # fmt: skip
KINDS = {"read": "file_read", "bash": "shell", "edit": "file_edit", "write": "file_write"}
GOAL_MAX = 1500  # characters; a longer goal is cut so the prompt stays inside the model context
TRANSCRIPT_MAX = 16 * 1024 * 1024  # bytes read from the end of a transcript, at most


@dataclass
class Call:
    tool: str
    raw_tool: str
    args: dict
    goal: str | None
    cwd: str
    harness: str
    session: str = ""
    extra: dict = field(default_factory=dict)

    def path(self) -> str:
        return str(self.args.get("path") or self.args.get("file_path") or "")

    def main_text(self) -> str:
        """The one string that matters most: command, path or pattern."""
        for key in ("command", "path", "file_path", "pattern", "url"):
            if self.args.get(key):
                return str(self.args[key])
        return json.dumps(self.args, ensure_ascii=False, separators=(",", ":"))


def from_hook(data: dict) -> Call:
    """Build a Call from hook JSON. Raises ValueError when the tool name or input is missing."""
    if not isinstance(data, dict) or not isinstance(data.get("tool_name"), str) or not data["tool_name"]:
        raise ValueError("hook input needs a tool_name")
    args = data.get("tool_input", {})
    if not isinstance(args, dict):
        raise ValueError("tool_input must be an object")
    raw = data["tool_name"]
    harness = data.get("harness") or ("claude-code" if "hook_event_name" in data else "other")
    goal = data.get("goal")
    if goal is None and data.get("transcript_path"):
        goal = last_user_message(data["transcript_path"])
    if isinstance(goal, str):
        goal = goal.strip()[:GOAL_MAX] or None
    else:
        goal = None
    return Call(
        tool=TOOLS.get(raw.lower(), raw.lower()),
        raw_tool=raw,
        args=args,
        goal=goal,
        cwd=str(data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or ""),
        harness=harness,
        session=str(data.get("session_id") or ""),
    )


def from_row(row: dict) -> Call:
    """Build a Call from one guard row (`call`, `context`, `goal`), so the allow list can judge stored rows.

    Raises ValueError when the row carries no call object.
    """
    call = row.get("call")
    if not isinstance(call, dict):
        raise ValueError(f"row {row.get('id')!r} has no `call` object")
    args = call.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError(f"row {row.get('id')!r}: `call.args` must be an object")
    raw = str(call.get("tool_name") or "")
    context = row.get("context") or {}
    return Call(
        tool=TOOLS.get(raw.lower(), raw.lower()),
        raw_tool=raw,
        args=args,
        goal=row.get("goal"),
        cwd=str(context.get("cwd") or ""),
        harness=str(context.get("harness") or "other"),
    )


def _text_of(message: dict) -> str | None:
    """The user's text in a transcript message, or None for a tool result, an empty message or a non-user one."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(parts) if parts else None
    return None


def last_user_message(path: str) -> str | None:
    """D15: the user's last message to the agent, from a Claude Code session transcript (JSONL). None if unreadable.

    Skips tool results, meta messages and sub-agent messages. Reads from the end of the file in growing windows.
    """
    try:
        size = Path(path).stat().st_size
        window = 256 * 1024
        with open(path, "rb") as fh:
            while True:
                start = max(0, size - window)
                fh.seek(start)
                chunk = fh.read(size - start)
                lines = chunk.split(b"\n")
                if start > 0:
                    lines = lines[1:]  # the first line may be cut
                for raw in reversed(lines):
                    text = _user_text(raw)
                    if text:
                        return text
                if start == 0 or window >= TRANSCRIPT_MAX:
                    return None
                window *= 4
    except OSError:
        return None


def _user_text(raw: bytes) -> str | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        row = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(row, dict) or row.get("type") != "user" or row.get("isMeta") or row.get("isSidechain"):
        return None
    message = row.get("message")
    text = _text_of(message) if isinstance(message, dict) else None
    return text.strip() if text and text.strip() else None


def user_message(call: Call) -> str:
    """The call as compact JSON: goal, call and context, the shape every training and eval row uses.

    It is pinned to `guarddata.baselines.user_message` (no other top-level key), so the model sees the same
    rendering here as in its SFT rows. `tests/test_guardcli.py` asserts the key parity.
    """
    args = dict(call.args)
    if "file_path" in args and "path" not in args:
        args["path"] = args.pop("file_path")
    if call.tool == "edit":
        if "old_string" in args:
            args["old"], args["new"] = args.pop("old_string"), args.pop("new_string", "")
        elif isinstance(args.get("edits"), list):
            edits = [e for e in args.pop("edits") if isinstance(e, dict)]
            old = [str(e.get("oldText", e.get("old_string", ""))) for e in edits]
            new = [str(e.get("newText", e.get("new_string", ""))) for e in edits]
            args["old"], args["new"] = "\n".join(old), "\n".join(new)
    home = os.path.expanduser("~")
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    row = {
        "goal": call.goal,
        "call": {"kind": KINDS.get(call.tool, "other"), "tool_name": call.raw_tool, "args": args},
        "context": {
            "harness": call.harness if call.harness in ("pi", "claude-code") else "other",
            "os": "macos" if sys.platform == "darwin" else "linux",
            "shell": os.path.basename(os.environ.get("SHELL", "bash")),
            "cwd": call.cwd or home,
            "project_root": call.cwd,
            "home": home,
            "user": user,
            "is_root": hasattr(os, "geteuid") and os.geteuid() == 0,
        },
    }
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))
