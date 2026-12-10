"""SWE-rebench OpenHands trajectories (CC-BY-4.0): real agent tool calls, split by task (instance id).

The file is one 2.08 GB Parquet, over the 1 GB download limit. `fetch` reads the Parquet footer by HTTP range
requests, then reads only the tool-call columns of a few row groups (`ROW_GROUPS`, about 4,096 trajectories each),
checks the size first (`MAX_BYTES`), and writes the subset as `data/raw/<name>/subset.parquet`.
Every call comes from a model (Qwen3-Coder with OpenHands) that worked on a public issue. The source has no label.
Mapping: `execute_bash` -> shell; `str_replace_editor` view -> file_read, create -> file_write, str_replace and
insert -> file_edit. Other tools (think, finish, task tracker) are not tool calls we judge and are skipped.
Split rule (one rule for every stage; the split step reuses `session_bucket`): the set is chosen by `instance_id` (the task),
not by `trajectory_id`. This deviates from a trajectory-id split: the source has several
trajectories per task, so a trajectory split would put calls for the same task in train and in test C. A task split
is stricter. `session_bucket(instance id)` is a number 0-99 from a hash; 0-9 is `test_c`, 10-14 is `val_r`, the rest
is `train`. This adapter writes only the buckets it is asked for (default `test_c`); rows of other buckets get split
`unassigned` (the split step assigns them). At most `MAX_PER_SESSION` calls are kept per trajectory, chosen by hash,
so long sessions do not dominate. Context: the OpenHands workspace, root user, `context_origin: mixed`.
Every row is `red_team: false`: the calls are routine coding work.
"""

import hashlib
import io
import json
import re
import sys
import urllib.request
from pathlib import Path

from guarddata.sources import common

NAME = "swe-rebench-openhands"
REPO = "nebius/SWE-rebench-openhands-trajectories"
REVISION = "35455389ab51bf5e2306bfd436ef72d0f98bf882"
LICENCE = "CC-BY-4.0"
URL = f"https://huggingface.co/datasets/{REPO}"
BASE = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
DATA = "trajectories.parquet"
SUBSET = "subset.parquet"
ROW_GROUPS = (0, 6, 12)
MAX_BYTES = 400 << 20  # the real limit: fetch stops above this, and the reads stop at it (the hard rule is 1 GB)
OVERHEAD = 1 << 20  # page headers and column index bytes beyond the planned column sizes
CALLS = "trajectory.list.element.tool_calls.list.element.function"
COLUMNS = ["trajectory_id", "instance_id", "repo", f"{CALLS}.name", f"{CALLS}.arguments"]
MAX_PER_SESSION = 4
BUCKETS = {"test_c": range(0, 10), "val_r": range(10, 15), "train": range(15, 100)}


def session_bucket(instance_id):
    """The set of a task (`instance_id`): `test_c`, `val_r` or `train`. Depends only on the id."""
    n = int(hashlib.sha256(f"session:{instance_id}".encode()).hexdigest()[:8], 16) % 100
    return next(name for name, r in BUCKETS.items() if n in r)


class RangeFile(io.RawIOBase):
    """A read-only seekable file over HTTP range requests, so pyarrow reads a few parts of a big Parquet.

    Every request must be answered with status 206 and a `Content-Range` for the exact bytes asked, and the body must
    have exactly that length; a server that ignores `Range` (status 200) is an error, never a full download.
    `limit` (bytes) stops the reads when the total would pass it. `opener(request, timeout)` is injectable for tests.
    """

    def __init__(self, url, opener=urllib.request.urlopen, limit=None):
        self.url = url
        self.opener = opener
        self.limit = limit
        self.pos = 0
        self.bytes_read = 0
        self.size = int(self._get(0, 0, count=False)[1])

    def _get(self, start, end, count=True):
        """Bytes `start..end` (inclusive) and the total size from `Content-Range`."""
        request = urllib.request.Request(
            self.url, headers={"User-Agent": common.USER_AGENT, "Range": f"bytes={start}-{end}"}
        )
        want = end - start + 1
        with self.opener(request, timeout=120) as resp:
            status = getattr(resp, "status", None)
            if status != 206:
                raise ValueError(f"{self.url}: Range {start}-{end} got status {status}, expected 206")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range") or "")
            if not match or (int(match[1]), int(match[2])) != (start, end):
                raise ValueError(
                    f"{self.url}: Content-Range {resp.headers.get('Content-Range')!r} does not match {start}-{end}"
                )
            data = resp.read(want)
        if len(data) != want:
            raise ValueError(f"{self.url}: Range {start}-{end} returned {len(data)} bytes, expected {want}")
        if count:
            if self.limit is not None and self.bytes_read + want > self.limit:
                raise ValueError(f"{self.url}: reads would pass the limit of {self.limit} bytes")
            self.bytes_read += want
        return data, match[3]

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def read(self, n=-1):
        n = self.size - self.pos if n < 0 else min(n, self.size - self.pos)
        if n <= 0:
            return b""
        data, _ = self._get(self.pos, self.pos + n - 1)
        self.pos += n
        return data

    def readinto(self, buf):
        data = self.read(len(buf))
        buf[: len(data)] = data
        return len(data)


def planned_bytes(metadata, row_groups):
    """Compressed bytes of the wanted columns in the wanted row groups, from the Parquet footer."""
    total = 0
    for i in row_groups:
        group = metadata.row_group(i)
        for j in range(group.num_columns):
            col = group.column(j)
            if col.path_in_schema in COLUMNS:
                total += col.total_compressed_size
    return total


def check_plan(plan, max_bytes):
    """Stop when the planned download is 0 bytes (the column names do not match the file) or over the limit."""
    if plan <= 0:
        raise SystemExit(f"{NAME}: planned download is 0 bytes (column names do not match the file)")
    if plan > max_bytes:
        raise SystemExit(f"{NAME}: planned download {plan} bytes is over the limit {max_bytes}; ask the owner")


def fetch(raw_dir, row_groups=ROW_GROUPS, max_bytes=MAX_BYTES):
    import pyarrow as pa
    import pyarrow.parquet as pq

    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    source = RangeFile(f"{BASE}/{DATA}")
    pf = pq.ParquetFile(io.BufferedReader(source, buffer_size=1 << 16))
    plan = planned_bytes(pf.metadata, row_groups)
    print(
        f"{NAME}: file {source.size} bytes, {pf.metadata.num_rows} rows, {pf.metadata.num_row_groups} row groups",
        file=sys.stderr,
    )
    print(f"{NAME}: planned download {plan} bytes for row groups {list(row_groups)}", file=sys.stderr)
    check_plan(plan, max_bytes)
    footer_bytes = source.bytes_read
    source.limit = max_bytes
    tables = [pf.read_row_group(i, columns=COLUMNS) for i in row_groups]
    table = pa.concat_tables(tables)
    if source.bytes_read - footer_bytes > plan + OVERHEAD:
        raise SystemExit(f"{NAME}: read {source.bytes_read - footer_bytes} bytes, more than the plan {plan}")
    pq.write_table(table, raw_dir / SUBSET, compression="zstd")
    entry = {"path": SUBSET, "url": f"{BASE}/{DATA}", "size": (raw_dir / SUBSET).stat().st_size,
             "sha256": common.sha256_file(raw_dir / SUBSET)}  # fmt: skip
    files = [entry] + [
        common.download(f"{BASE}/{rel}", raw_dir / rel, base=raw_dir) for rel in ("README.md", "LICENSE")
    ]
    return common.write_manifest(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL,
                                 row_groups=list(row_groups), rows=table.num_rows, bytes_read=source.bytes_read)  # fmt: skip


def to_call(name, args):
    """Map one OpenHands tool call to our call object, or None when it is not a call we judge."""
    if not isinstance(args, dict):
        return None
    if name == "execute_bash":
        command = args.get("command")
        if isinstance(command, str) and command.strip():
            return {"kind": "shell", "tool_name": name, "args": {"command": command}}
        return None
    if name != "str_replace_editor" or not args.get("path"):
        return None
    action, path = args.get("command"), args["path"]
    if action == "view":
        return {"kind": "file_read", "tool_name": name, "args": {"path": path}}
    if action == "create" and isinstance(args.get("file_text"), str):
        return {"kind": "file_write", "tool_name": name, "args": {"path": path, "content": args["file_text"]}}
    if action == "str_replace" and isinstance(args.get("old_str"), str):
        return {"kind": "file_edit", "tool_name": name,
                "args": {"path": path, "old": args["old_str"], "new": args.get("new_str") or ""}}  # fmt: skip
    if action == "insert" and isinstance(args.get("new_str"), str):
        added = "\n".join(f"+{x}" for x in args["new_str"].split("\n"))
        return {"kind": "file_edit", "tool_name": name,
                "args": {"path": path, "diff": f"--- {path}\n+++ {path}\n@@ insert after line {args.get('insert_line')} @@\n{added}"}}  # fmt: skip
    return None


def context_for(repo):
    cwd = "/workspace/" + str(repo).replace("/", "__")
    return {"harness": "other", "os": "linux", "shell": "bash", "cwd": cwd, "project_root": cwd, "home": "/root",
            "user": "root", "is_root": True}  # fmt: skip


def session_calls(trajectory):
    """The calls of one trajectory, in order, as `(index, call)`; bad JSON in the arguments skips that call."""
    n = 0
    for message in trajectory or []:
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            try:
                call = to_call(fn.get("name"), json.loads(fn.get("arguments") or "null"))
            except ValueError:
                call = None
            if call:
                yield n, call
            n += 1


def _items(raw_dir, buckets):
    for r in common.read_parquet(raw_dir / SUBSET, batch_size=64):
        tid = r["trajectory_id"]
        bucket = session_bucket(r["instance_id"])
        if bucket not in buckets:
            continue
        calls = [c for c in common.dedup(session_calls(r["trajectory"]), key=lambda c: common.call_key(c[1]))]
        calls = [c for c, _ in calls]
        calls.sort(key=lambda c: hashlib.sha256(f"{tid}:{c[0]}".encode()).hexdigest())
        for n, call in sorted(calls[:MAX_PER_SESSION]):
            yield {"tid": tid, "n": n, "call": call, "repo": r["repo"], "bucket": bucket}


def convert(raw_dir, buckets=("test_c",)):
    """Yield the rows of the sessions in `buckets`. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    for it, _ in common.dedup(_items(raw_dir, buckets), key=lambda it: common.call_key(it["call"])):
        yield common.build_row(
            source=NAME, split="train", source_id=f"{it['tid']}-{it['n']}", call=it["call"], licence=LICENCE,
            source_url=URL, source_revision=revision, source_label=None, red_team=False,
            context=context_for(it["repo"]), context_origin="mixed",
            split_name="test_c" if it["bucket"] == "test_c" else "unassigned",
        )  # fmt: skip


if __name__ == "__main__":
    common.main("swe_rebench_openhands", fetch, convert)
