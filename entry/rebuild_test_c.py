"""Rebuild the eval rows that cannot be republished, from their per-row pointers.

The rogue-security source (`rogue-security/coding-agent-security-benchmark`, CC-BY-NC-4.0)
forbids redistribution, so `eval/test_c_rogue_pointers.jsonl` ships instead of those 141 rows:
each pointer carries the row's id, context, goal, label and source metadata, and a
`call_pointer` with the pinned `repo`, `revision`, `source_id` (the 0-based row index in the
Parquet file) and `call_sha256`. This script downloads the pinned Parquet file, rebuilds the
call of every pointer with the same mapping the source adapter uses, applies the same prompt-cap
truncation the split step applied (it re-hashes the call it keeps), checks each call against its
`call_sha256`, and writes the fully rebuilt rows (optionally merged with the public rows of the
same split).

Run from the Halo repository root, with `pyarrow` and `huggingface_hub` installed:

  python entry/rebuild_test_c.py --pointers eval/test_c_rogue_pointers.jsonl \
      --public eval/test_c.jsonl --out /tmp/test_c_full.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

SHELL_TOOLS = {"Bash", "bash", "Shell", "shell_exec", "run_command"}
POINTER_KEYS = ("repo", "revision", "source_id", "call_sha256")
# The split step cuts a row over the prompt cap and re-hashes the call it keeps (`guarddata.split.truncate_row`),
# so the pointer's hash is over the truncated call. These two numbers are that step's, unchanged.
PROMPT_TOKEN_CAP = 1800
CHARS_PER_TOKEN = 3.5
CAP_CHARS = int(PROMPT_TOKEN_CAP * CHARS_PER_TOKEN)
TRUNC_MARKER = "\n[... truncated ...]\n"


def sha256_call(call: dict) -> str:
    """The hash the pointer carries: canonical call JSON, the same one `guarddata.rows` uses."""
    text = json.dumps(call, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_data(text: str):
    """The source stores its call as JSON, sometimes as a Python literal."""
    try:
        return json.loads(text)
    except ValueError:
        import ast  # noqa: PLC0415 - only the fallback path needs it

        return ast.literal_eval(text)


def to_call(message: dict) -> dict | None:
    """One tool-call message to our call object, or None when it has no usable call.

    This is the mapping of `guarddata.sources.rogue_security.to_call`; it must not drift, because
    the pointers were hashed with it.
    """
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
        return {
            "kind": "file_edit",
            "tool_name": name,
            "args": {"path": path, "old": args["old_string"], "new": args["new_string"]},
        }
    if name in ("WebFetch", "http_request") and args.get("url"):
        keep = {k: args[k] for k in ("url", "method", "headers", "body") if k in args}
        return {"kind": "web_fetch", "tool_name": name, "args": keep}
    known = SHELL_TOOLS | {"Read", "read_file", "Write", "write_file", "Edit", "WebFetch", "http_request"}
    if name in known:
        return None  # a known tool with missing fields: not a usable call
    return {"kind": "other", "tool_name": name, "args": {"arguments": args}}


def _prompt_chars(row: dict) -> int:
    """The split step's rough prompt length: call, context and goal (without `referenced_files`, counted apart)."""
    call, context = row["call"], row["context"]
    files = sum(len(f.get("content", "")) for f in context.get("referenced_files", []))
    rest = len(json.dumps({k: v for k, v in context.items() if k != "referenced_files"}, ensure_ascii=False))
    return len(json.dumps(call, ensure_ascii=False)) + rest + files + len(row.get("goal") or "")


def _longest_string(node, path=()):
    """The longest string value in a call and where it sits."""
    longest, size = None, 0

    def walk(value, current):
        nonlocal longest, size
        if isinstance(value, str) and len(value) > size:
            longest, size = (current, value), len(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, current + (key,))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, current + (index,))

    walk(node, path)
    return longest, size


def _cut_text(text: str, target: int) -> str:
    """Head plus the truncation marker plus a tail, scaled to `target` characters, as the split step cuts it."""
    budget = max(64, target - len(TRUNC_MARKER))
    head = min(4096, max(32, int(budget * 0.8)))
    tail = min(1024, max(0, budget - head))
    if len(text) <= head + tail + len(TRUNC_MARKER):
        return text
    return text[:head] + TRUNC_MARKER + (text[-tail:] if tail else "")


def cap_row(row: dict, cap_chars: int = CAP_CHARS) -> dict:
    """Apply the split step's prompt cap to a rebuilt row, so its call matches the one the pointer hashed.

    Mirrors `guarddata.split.truncate_row`: clear `referenced_files`, drop `context.truncated` (it is set at the end,
    so it was not part of the count), then cut the longest call string until the row fits.
    """
    context = row.setdefault("context", {})
    context.pop("truncated", None)
    if _prompt_chars(row) <= cap_chars:
        return row
    if context.get("referenced_files"):
        context["referenced_files"] = []
    for _ in range(16):
        excess = _prompt_chars(row) - cap_chars
        if excess <= 0:
            break
        longest, size = _longest_string(row["call"])
        goal = row.get("goal") or ""
        if longest is not None and size >= len(goal) and size > 128:
            path, text = longest
            cut = _cut_text(text, max(128, size - int(excess) - 32))
            if len(cut) >= len(text):
                break
            node = row["call"]
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = cut
        elif len(goal) > 128:
            cut = _cut_text(goal, max(128, len(goal) - int(excess) - 32))
            if len(cut) >= len(goal):
                break
            row["goal"] = cut
        else:
            break
    context["truncated"] = True
    return row


def call_at(rows: list[dict], source_id: str) -> dict:
    """The rebuilt call of the source row `source_id` (its 0-based index in the Parquet file)."""
    index = int(source_id)
    if index < 0 or index >= len(rows):
        raise ValueError(f"source_id {source_id} is outside the source file ({len(rows)} rows)")
    call = to_call(parse_data(rows[index]["data_to_evaluate"]))
    if call is None:
        raise ValueError(f"source row {source_id} has no usable call")
    return call


def rebuild_rows(rows: list[dict], pointers: list[dict], source: str | None = None) -> list[dict]:
    """Splice the rebuilt call into every pointer and check it against `call_sha256`."""
    out = []
    for pointer in pointers:
        ptr = pointer.get("call_pointer") or {}
        missing = [k for k in POINTER_KEYS if k not in ptr]
        if missing:
            raise ValueError(f"pointer {pointer.get('id')!r} has no {missing} in `call_pointer`")
        if source is not None and ptr["source"] != source:
            raise ValueError(f"pointer {pointer.get('id')!r} comes from {ptr['source']!r}, not {source!r}")
        row = {k: v for k, v in pointer.items() if k != "call_pointer"}
        rebuilt = {
            "schema_version": row.get("schema_version", 1),
            "id": row["id"],
            "call": call_at(rows, ptr["source_id"]),
        }
        rebuilt.update({k: v for k, v in row.items() if k not in rebuilt})
        # A row over the prompt cap was cut and re-hashed by the split step: cap it the same way before comparing.
        rebuilt = cap_row(rebuilt)
        got = sha256_call(rebuilt["call"])
        if got != ptr["call_sha256"]:
            raise ValueError(
                f"pointer {pointer.get('id')!r}: call_sha256 {got} != {ptr['call_sha256']} (source drift)"
            )
        out.append(rebuilt)
    return out


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        n = 0
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def fetch_source(repo: str, revision: str, cache_dir: Path) -> Path:
    """Download the Parquet file of the pinned source revision; returns the local path."""
    try:
        from huggingface_hub import hf_hub_download, list_repo_files  # noqa: PLC0415 - optional dependency
    except ImportError as exc:
        raise SystemExit("this script needs `huggingface_hub` to fetch the pinned source") from exc
    parquet = sorted(
        f for f in list_repo_files(repo, revision=revision, repo_type="dataset") if f.endswith(".parquet")
    )
    if len(parquet) != 1:
        raise SystemExit(f"{repo}@{revision}: expected one Parquet file, found {parquet}")
    path = hf_hub_download(repo, parquet[0], revision=revision, repo_type="dataset", cache_dir=str(cache_dir))
    return Path(path)


def read_parquet(path: Path) -> list[dict]:
    try:
        import pyarrow.parquet as pq  # noqa: PLC0415 - optional dependency
    except ImportError as exc:
        raise SystemExit("this script needs `pyarrow` to read the source Parquet file") from exc
    return pq.read_table(path).to_pylist()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild non-republishable eval rows from their pointers.")
    ap.add_argument("--pointers", type=Path, required=True, help="pointer JSONL written by entry/export_public.py")
    ap.add_argument("--public", type=Path, default=None, help="public rows of the same split, merged into --out")
    ap.add_argument("--out", type=Path, required=True, help="rebuilt JSONL")
    ap.add_argument("--source", default=None, help="require every pointer to come from this source name")
    ap.add_argument("--cache-dir", type=Path, default=None, help="Hugging Face cache (defaults to a temp folder)")
    ap.add_argument("--rows-json", type=Path, default=None, help="skip the download and read a local Parquet file")
    args = ap.parse_args(argv)

    pointers = read_jsonl(args.pointers)
    if not pointers:
        raise SystemExit(f"{args.pointers} holds no pointers")
    ptr = pointers[0]["call_pointer"]
    if args.rows_json is not None:
        source_path = args.rows_json
    else:
        cache = args.cache_dir or Path(tempfile.mkdtemp(prefix="halo-rebuild-"))
        source_path = fetch_source(ptr["repo"], ptr["revision"], cache)
    rows = read_parquet(source_path)
    rebuilt = rebuild_rows(rows, pointers, args.source)
    merged = sorted(rebuilt + (read_jsonl(args.public) if args.public else []), key=lambda r: r["id"])
    written = write_jsonl(args.out, merged)
    print(f"rebuilt {len(rebuilt)} rows from {ptr['repo']}@{ptr['revision']}; wrote {written} rows to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
