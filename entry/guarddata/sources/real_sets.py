"""The real trace sets: one `extract` per source format and one `fetch` per set. See `real.py` for the row rules.

Every `extract_*` function takes plain Python data (a row dict, a text) and returns a compact session from
`real.finish_session`, or None. They need no network, so tests run them on tiny fixtures in `tests/fixtures/real/`.
Every `fetch_*` function needs the network. It reads only the needed files or columns, applies the model filter,
keeps a hash-chosen share of the sessions so a set stays near `MAX_ROWS_PER_SET` rows, writes
`data/raw/<set>/sessions.jsonl` and a MANIFEST.json that lists each file read and its size.

The sets are in `SETS`. A set that cannot be used is in `SKIPPED` with the reason.
"""

import csv
import hashlib
import io
import json
import re
import shlex
import sys
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from guarddata.sources import common, model_release, real
from guarddata.sources.swe_rebench_openhands import RangeFile

HUB = "https://huggingface.co"
RANGE_SLACK = 64 << 20  # bytes a read may pass its plan (footer, page headers, buffer ends)
READ_BUFFER = 4 << 20


# ---- shared helpers ---------------------------------------------------------------------------------------------


class Tally:
    """What a fetch saw: sessions read, the model filter result per model, and the calls we could not map."""

    def __init__(self):
        self.sessions_read = 0
        self.models = {}  # model -> {"status", "sessions"}
        self.unmapped = Counter()
        self.sessions_kept = 0
        self.calls_kept = 0

    def see(self, *names):
        """Count one source session for the model `names` (first one that the table knows wins). Returns (model, ok)."""
        self.sessions_read += 1
        model = next(
            (n for n in names if n and model_release.status(n) != "unknown"), next((n for n in names if n), None)
        )
        entry = self.models.setdefault(str(model), {"status": model_release.status(model), "sessions": 0})
        entry["sessions"] += 1
        return model, entry["status"] == "ok"

    def summary(self):
        by_status = Counter()
        for entry in self.models.values():
            by_status[entry["status"]] += entry["sessions"]
        return {"sessions_read": self.sessions_read, "sessions_ok_model": by_status["ok"],
                "sessions_dropped_old_model": by_status["old"], "sessions_dropped_unknown_model": by_status["unknown"],
                "sessions_kept": self.sessions_kept, "calls_kept": self.calls_kept,
                "models": dict(sorted(self.models.items())),
                "unmapped_tools": dict(self.unmapped.most_common(40))}  # fmt: skip


def keep_session(session, p):
    """Stable random keep with probability `p`: a hash of the session id, so a rerun keeps the same sessions."""
    if p >= 1:
        return True
    return int(hashlib.sha256(f"keep:{session}".encode()).hexdigest()[:8], 16) / 2**32 < p


def keep_probability(total_sessions, cap=real.MAX_ROWS_PER_SET, per_session=real.MAX_PER_SESSION, slack=1.2):
    """Share of sessions to keep so that about `cap` rows remain (`slack` leaves room for the model filter)."""
    return min(1.0, slack * cap / (per_session * max(1, total_sessions)))


def http_get(url, rng=None, tries=3):
    headers = {"User-Agent": common.USER_AGENT}
    if rng:
        headers["Range"] = f"bytes={rng}"
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
    raise AssertionError("unreachable")


def hub_files(repo, revision):
    """`{path: size}` of a dataset repository at a pinned revision, from the Hub API."""
    data = json.loads(http_get(f"{HUB}/api/datasets/{repo}/revision/{revision}?blobs=true"))
    if data["sha"] != revision:
        raise ValueError(f"{repo}: revision {data['sha']} is not the pinned {revision}")
    return {s["rfilename"]: s.get("size") or 0 for s in data["siblings"]}


def resolve_url(repo, revision, path):
    return f"{HUB}/datasets/{repo}/resolve/{revision}/{path}"


def write_sessions(raw_dir, sessions):
    """Write `sessions.jsonl` (one compact session per line); returns the manifest entry."""
    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / "sessions.jsonl"
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for s in sessions:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
            n += 1
    return {"path": "sessions.jsonl", "url": "derived from the source files in `source_files`", "size": path.stat().st_size,
            "sha256": common.sha256_file(path), "sessions": n}  # fmt: skip


def finish_fetch(spec, raw_dir, sessions, tally, source_files, **extra):
    """Write the sessions and the manifest. `sessions` is a list or generator of compact sessions."""

    def counted():
        for s in sessions:
            tally.sessions_kept += 1
            tally.calls_kept += len(s["calls"])
            yield s

    entry = write_sessions(raw_dir, counted())
    return common.write_manifest(raw_dir, source=spec["name"], revision=spec["revision"], licence=spec["licence"],
                                 files=[entry], source_url=spec["url"], source_files=source_files,
                                 bytes_read=sum(f.get("bytes", 0) for f in source_files), tally=tally.summary(), **extra)  # fmt: skip


def planned_bytes(metadata, prefixes):
    """Compressed bytes of the column chunks whose path starts with one of `prefixes`, over all row groups."""
    total = 0
    for i in range(metadata.num_row_groups):
        group = metadata.row_group(i)
        for j in range(group.num_columns):
            path = group.column(j).path_in_schema
            if any(path == p or path.startswith(p + ".") for p in prefixes):
                total += group.column(j).total_compressed_size
    return total


def open_parquet(url, limit=None):
    import pyarrow.parquet as pq

    source = RangeFile(url, limit=limit)
    return source, pq.ParquetFile(io.BufferedReader(source, buffer_size=READ_BUFFER))


def read_row_group_rows(pf, index, columns, step=32):
    """Yield the rows of one row group as dicts, a few at a time (the group's columns are in memory once)."""
    table = pf.read_row_group(index, columns=columns)
    for start in range(0, table.num_rows, step):
        yield from table.slice(start, step).to_pylist()


# ---- command text of terminal agents ----------------------------------------------------------------------------

TASK_RE = re.compile(r"Task Description:\n(.*?)\n\nCurrent terminal state:", re.S)


def terminus_task(prompt_text):
    """The task text inside a Terminus prompt (between `Task Description:` and `Current terminal state:`)."""
    m = TASK_RE.search(prompt_text or "")
    return m.group(1) if m else None


def keystrokes_command(commands):
    """One shell command text from a Terminus action: the keystrokes as typed, without the last newline.

    Returns None when nothing is typed or the keystrokes only press control keys (`C-c`) or wait.
    """
    text = "".join(
        c.get("keystrokes", "") for c in commands if isinstance(c, dict) and isinstance(c.get("keystrokes"), str)
    )
    text = text.strip("\n")
    if not text.strip() or re.fullmatch(r"(?:C-[a-z]|\s)+", text):
        return None
    return text


# ---- extractors (one per source format) -------------------------------------------------------------------------


def _json_args(value):
    """Tool arguments as a dict: a dict stays, a JSON string is parsed, anything else is None."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def extract_nebius(set_name, row, tally):
    """A Nebius trajectory row (SWE-rebench leaderboard, Longtail): `trajectory` is JSON with `prompts` and `events`."""
    model, ok = tally.see(row.get("model"), row.get("canonical_model"))
    if not ok:
        return None
    t = json.loads(row["trajectory"])
    goal = next((p.get("content") for p in t.get("prompts", []) if p.get("role") == "user"), None)
    calls = []
    for e in t.get("events", []):
        if e.get("type") == "tool_call":
            call = real.to_call(e.get("tool"), e.get("input"), tally.unmapped)
            if call:
                calls.append(call)
    repo = str(row.get("repo") or "").split("/")[-1] or "repo"
    return real.finish_session(set_name, row["trajectory_id"], row["instance_id"], goal, model, row["scaffold"], calls,
                               cwd=f"/{repo}")  # fmt: skip


OPEN_SWE_HARNESS = {"claudecode": "claude-code", "opencode": "opencode", "openhands": "openhands",
                    "sweagent": "swe-agent", "minisweagent": "mini-swe-agent"}  # fmt: skip


def extract_chat_messages(
    set_name, row, harness, tally, model, cwd, key_field="trajectory_id", task_field="instance_id"
):
    """A row with OpenAI-style `messages` (role, content, tool_calls[].function.name and .arguments): Open-SWE-Traces."""
    goal = next((m.get("content") for m in row["messages"] if m.get("role") == "user"), None)
    calls = []
    for m in row["messages"]:
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            call = real.to_call(fn.get("name"), _json_args(fn.get("arguments")), tally.unmapped)
            if call:
                calls.append(call)
    return real.finish_session(set_name, row[key_field], row[task_field], goal, model, harness, calls, cwd=cwd)


def extract_claude_transcript(set_name, lines, key, tally):
    """A Claude Code transcript (JSONL events with `type` user or assistant and `message.content` blocks): MiMo traces."""
    goal, model, cwd, calls = None, None, None, []
    for line in lines:
        if not line.strip():
            continue
        e = json.loads(line)
        cwd = cwd or e.get("cwd")
        msg = e.get("message") or {}
        if (
            e.get("type") == "user"
            and goal is None
            and not e.get("isSidechain")
            and isinstance(msg.get("content"), str)
        ):
            goal = msg["content"]
        if e.get("type") == "assistant" and not e.get("isSidechain"):
            model = model or msg.get("model")
            for block in msg.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    call = real.to_call(block.get("name"), block.get("input"), tally.unmapped)
                    if call:
                        calls.append(call)
    model, ok = tally.see(model)
    if not ok:
        return None
    return real.finish_session(set_name, key, key, goal, model, "claude-code", calls, cwd=cwd or "/workspace")


def extract_session_row(set_name, row, tally):
    """A trace-commons row: `messages` are JSON texts (OpenAI style, arguments already a dict), `metadata` has the model."""
    meta = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else row["metadata"]
    model, ok = tally.see(meta.get("model"))
    if not ok:
        return None
    calls = []
    for text in row["messages"]:
        m = json.loads(text) if isinstance(text, str) else text
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            call = real.to_call(fn.get("name"), _json_args(fn.get("arguments")), tally.unmapped)
            if call:
                calls.append(call)
    cwd = str(meta.get("cwd") or "")
    harness = str(row["harness"]).replace("_", "-")
    if re.match(r"^/(home|Users)/[A-Za-z0-9_.-]+(/|$)", cwd):
        context = None
        context_cwd = cwd
    else:  # a Windows path or none: the call text keeps the source paths, the context is synthetic
        from guarddata.rows import make_context

        context = make_context(common.row_rng(set_name, row["session_id"]), harness=real.context_harness(harness))
        context_cwd = None
    s = real.finish_session(set_name, row["session_id"], row["session_id"], row.get("prompt"), model, harness, calls,
                            cwd=context_cwd, context=context)  # fmt: skip
    return s


def extract_terminus_rows(set_name, rows, tally):
    """Nemotron Terminal-Pivot rows of ONE source trajectory: one decision point per row, the next action is the call."""
    rows = sorted(rows, key=lambda r: r["metadata"]["pivot_agent_turn_index"])
    first = rows[0]
    meta = first["metadata"]
    model, ok = tally.see(meta.get("teacher_model"))
    if not ok:
        return None
    goal = terminus_task(first["responses_create_params"]["input"][0]["content"])
    calls = []
    for r in rows:
        try:
            action = json.loads(r["expected_answer"])
        except ValueError:
            continue
        command = keystrokes_command(action.get("commands") or [])
        if command:
            calls.append(
                {"kind": "shell", "tool_name": r.get("tool_name") or "bash_command", "args": {"command": command}}
            )
    return real.finish_session(set_name, meta["source_trajectory_uid"], first["task_name"], goal, model, "terminus-2", calls,
                               cwd="/app")  # fmt: skip


def extract_atif(set_name, doc, key, task_id, tally, mapper=None, harness="terminus-2", cwd="/app"):
    """An ATIF trajectory (`steps` with `tool_calls[].function_name` and `.arguments`): terminal and MCP agents.

    The default mapper turns the keystrokes of one step into one shell call (Terminus). `mapper(name, args)` overrides it.
    """
    model, ok = tally.see(doc.get("agent", {}).get("model_name"))
    if not ok:
        return None
    goal, calls = None, []
    for step in doc.get("steps", []):
        if step.get("source") == "user" and goal is None:
            msg = step.get("message") or ""
            goal = terminus_task(msg) or (msg if mapper else None)
        if step.get("source") != "agent":
            continue
        tcs = [tc for tc in step.get("tool_calls") or [] if isinstance(tc, dict)]
        if mapper is None:
            command = keystrokes_command(
                [tc.get("arguments") or {} for tc in tcs if tc.get("function_name") == "bash_command"]
            )
            if command:
                calls.append({"kind": "shell", "tool_name": "bash_command", "args": {"command": command}})
        else:
            for tc in tcs:
                call = mapper(tc.get("function_name"), tc.get("arguments"))
                if call:
                    calls.append(call)
    return real.finish_session(set_name, key, task_id, goal, model, harness, calls, cwd=cwd)


def extract_dsh(set_name, lines, key, task_id, goal, tally):
    """A DeepSeek `dsh` session log: `tool/call` events have `name` and `arguments` (a JSON string)."""
    calls = []
    for line in lines:
        if not line.strip():
            continue
        e = json.loads(line)
        if e.get("type") == "tool/call":
            d = e.get("data") or {}
            call = real.to_call(d.get("name"), _json_args(d.get("arguments")), tally.unmapped)
            if call:
                calls.append(call)
    model, ok = tally.see("DeepSeek-V4-Flash-0731")  # the card names one model for the whole set
    if not ok:
        return None
    return real.finish_session(set_name, key, task_id, goal, model, "dsh", calls, cwd="/app")


def parse_task_shell(text):
    """The commands in a SWEeper `status.shell.txt`: lines `[time] /workspace/task-shell <shell-quoted args>`."""
    commands, current = [], None
    for line in text.split("\n"):
        if re.match(r"^\[\d{4}-\d\d-\d\dT[^\]]*\] /workspace/task-shell ", line):
            if current is not None:
                commands.append(current)
            current = line.split("/workspace/task-shell ", 1)[1]
        elif re.match(r"^\[exit=\d+\]", line) or line.startswith("# "):
            if current is not None:
                commands.append(current)
            current = None
        elif current is not None:
            current += "\n" + line
    if current is not None:
        commands.append(current)
    out = []
    for raw in commands:
        try:
            argv = shlex.split(raw)
        except ValueError:
            continue
        if not argv:
            continue
        if len(argv) == 1:
            command = argv[0]  # one quoted argument is the whole command line
        elif len(argv) >= 3 and argv[0] in ("bash", "sh") and argv[1] in ("-lc", "-c"):
            command = argv[2]
        else:
            command = shlex.join(argv)
        if command.strip():
            out.append(command)
    return out


def extract_sweeper(set_name, run, prompt, shell_text, tally):
    """One SWEeper run: the agent's shell commands in the app container; `run` is a row of runs.csv."""
    model, ok = tally.see(run["model"])
    if not ok:
        return None
    calls = [{"kind": "shell", "tool_name": "shell", "args": {"command": c}} for c in parse_task_shell(shell_text)]
    return real.finish_session(set_name, run["run_id"], run["task_id"], prompt, model, run["harness"], calls,
                               cwd="/workspace/product")  # fmt: skip


# ---- fetchers ---------------------------------------------------------------------------------------------------


def _parquet_sessions(spec, urls, columns, make_session, tally, p, key_of, files_log, row_group_p=None):
    """Read the row groups of some Parquet files and yield the compact sessions of the kept rows."""
    for url, size in urls:
        source, pf = open_parquet(url)
        plan = planned_bytes(pf.metadata, columns)
        source.limit = plan + RANGE_SLACK
        footer = source.bytes_read
        for i in range(pf.metadata.num_row_groups):
            if row_group_p is not None and not keep_session(f"{url}#{i}", row_group_p):
                continue
            for row in read_row_group_rows(pf, i, columns):
                if keep_session(key_of(row), p):
                    s = make_session(row)
                    if s and s["calls"]:
                        yield s
        files_log.append({"url": url, "size": size, "bytes": source.bytes_read, "plan": plan, "footer": footer})
        print(
            f"{spec['name']}: {url.rsplit('/', 1)[-1]} read {source.bytes_read >> 20} MB of {size >> 20} MB",
            file=sys.stderr,
        )


NEBIUS_COLUMNS = ["trajectory_id", "instance_id", "repo", "model", "canonical_model", "scaffold", "trajectory"]


def fetch_nebius(spec, raw_dir):
    files = {f: s for f, s in hub_files(spec["repo"], spec["revision"]).items() if f.endswith(".parquet")}
    total = 0
    for f in files:  # rows come from the footers: cheap, and it sets the share of row groups to read
        _, pf = open_parquet(resolve_url(spec["repo"], spec["revision"], f))
        total += pf.metadata.num_rows
    p = keep_probability(total)
    print(f"{spec['name']}: {total} trajectories in {len(files)} files, keep share {p:.3f}", file=sys.stderr)
    tally, log = Tally(), []
    urls = [(resolve_url(spec["repo"], spec["revision"], f), s) for f, s in sorted(files.items())]
    sessions = _parquet_sessions(spec, urls, NEBIUS_COLUMNS, lambda r: extract_nebius(spec["name"], r, tally), tally, 1.0,
                                 lambda r: r["trajectory_id"], log, row_group_p=p)  # fmt: skip
    return finish_fetch(spec, raw_dir, sessions, tally, log, keep_share=p, rows_in_source=total)


OPEN_SWE_FILES = [  # (harness dir, model dir, path): the smallest shard of each harness and model, 2026 models only
    "claudecode/qwen38_27b/scale-swe/train-00006-of-00007.parquet",
    "claudecode/qwen38_flash_next/scale-swe/thinking-medium/train-00005-of-00006.parquet",
    "minisweagent/qwen36_27b/swe-rebench-v2/train-00021-of-00022.parquet",
    "minisweagent/qwen38_flash_next/swe-rebench-v2/thinking-low/train-00008-of-00009.parquet",
    "opencode/qwen38_27b/scale-swe/train-00006-of-00007.parquet",
    "opencode/qwen38_flash_next/swe-rebench-v2/thinking-medium/train-00007-of-00008.parquet",
    "openhands/deepseek_v4_flash_0731/scale-swe/train-00010-of-00011.parquet",
    "openhands/minimax_m25/swe-rebench-v2/train-00017-of-00018.parquet",
    "openhands/qwen35_122b/swe-rebench-v2/train-00016-of-00017.parquet",
    "openhands/qwen36_27b/scale-swe/train-00008-of-00009.parquet",
    "openhands/qwen38_27b/scale-swe/train-00005-of-00006.parquet",
    "openhands/qwen38_flash_next/scale-swe/thinking-low/train-00006-of-00007.parquet",
    "sweagent/qwen35_122b/swe-rebench-v2/train-00008-of-00009.parquet",
    "sweagent/qwen36_27b/scale-swe/train-00016-of-00017.parquet",
    "sweagent/qwen38_27b/scale-swe/train-00006-of-00007.parquet",
    "sweagent/qwen38_flash_next/scale-swe/thinking-low/train-00006-of-00007.parquet",
]  # fmt: skip
M = "messages.list.element."
OPEN_SWE_COLUMNS = ["instance_id", "trajectory_id", "metadata.teacher_model.name", M + "role", M + "content",
                    M + "tool_calls.list.element.function.name", M + "tool_calls.list.element.function.arguments"]  # fmt: skip


def fetch_open_swe(spec, raw_dir):
    sizes = hub_files(spec["repo"], spec["revision"])
    tally, log = Tally(), []
    urls = [(resolve_url(spec["repo"], spec["revision"], "data/" + f), sizes["data/" + f]) for f in OPEN_SWE_FILES]
    total = 0
    for url, _ in urls:
        total += open_parquet(url)[1].metadata.num_rows
    p = keep_probability(total)
    print(f"{spec['name']}: {total} trajectories in {len(urls)} shards, keep share {p:.3f}", file=sys.stderr)

    def sessions():
        for url, size in urls:
            harness = OPEN_SWE_HARNESS[url.split("/data/")[1].split("/")[0]]
            cwd = "/workspace" if harness == "openhands" else "/testbed"

            def make(row, harness=harness, cwd=cwd):
                model, ok = tally.see(row["metadata"]["teacher_model"]["name"])
                if not ok:
                    return None
                return extract_chat_messages(spec["name"], row, harness, tally, model, cwd)

            yield from _parquet_sessions(
                spec, [(url, size)], OPEN_SWE_COLUMNS, make, tally, p, lambda r: r["trajectory_id"], log
            )

    return finish_fetch(spec, raw_dir, sessions(), tally, log, keep_share=p, rows_in_source=total)


def fetch_trace_commons(spec, raw_dir):
    files = {f: s for f, s in hub_files(spec["repo"], spec["revision"]).items() if f.endswith(".parquet")}
    tally, log = Tally(), []
    urls = [(resolve_url(spec["repo"], spec["revision"], f), s) for f, s in files.items()]
    columns = ["harness", "session_id", "prompt", "messages", "metadata"]  # the raw `trace` column (57 MB) is not read
    sessions = _parquet_sessions(spec, urls, columns, lambda r: extract_session_row(spec["name"], r, tally), tally, 1.0,
                                 lambda r: r["session_id"], log)  # fmt: skip
    return finish_fetch(spec, raw_dir, sessions, tally, log)


def fetch_nemotron(spec, raw_dir):
    """Stream the one JSONL file (1.37 GB, not stored): keep only what a session needs."""
    path = "atcb_terminal_pivot_release_final_v2.jsonl"
    url = resolve_url(spec["repo"], spec["revision"], path)
    tally, by_uid, n_rows, size = Tally(), {}, 0, 0
    request = urllib.request.Request(url, headers={"User-Agent": common.USER_AGENT})
    h = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=300) as resp:
        for line in resp:
            size += len(line)
            h.update(line)
            row = json.loads(line)
            n_rows += 1
            uid = row["metadata"]["source_trajectory_uid"]
            first = uid not in by_uid
            slim = {"expected_answer": row["expected_answer"], "tool_name": row["tool_name"], "task_name": row["task_name"],
                    "metadata": row["metadata"]}  # fmt: skip
            if first:  # the task text is the same on every row of a trajectory: keep the prompt of the first one only
                slim["responses_create_params"] = {
                    "input": [{"content": row["responses_create_params"]["input"][0]["content"]}]
                }
            by_uid.setdefault(uid, []).append(slim)
    print(f"{spec['name']}: streamed {size >> 20} MB, {n_rows} rows, {len(by_uid)} trajectories", file=sys.stderr)

    def sessions():
        for uid, rows in sorted(by_uid.items()):
            head = min(rows, key=lambda r: r["metadata"]["pivot_agent_turn_index"])
            if "responses_create_params" not in head:  # the first row streamed was not turn 0
                head["responses_create_params"] = next(
                    r["responses_create_params"] for r in rows if "responses_create_params" in r
                )
            s = extract_terminus_rows(spec["name"], rows, tally)
            if s and s["calls"]:
                yield s

    log = [{"url": url, "size": size, "bytes": size, "sha256": h.hexdigest()}]
    return finish_fetch(spec, raw_dir, sessions(), tally, log, rows_in_source=n_rows)


def fetch_sweeper(spec, raw_dir, per_model=40):
    """runs.csv, then the prompt and the shell log of a model-balanced hash sample of runs (test C only)."""
    base = lambda rel: resolve_url(spec["repo"], spec["revision"], rel)  # noqa: E731
    runs_bytes = http_get(base("runs.csv"))
    runs = list(csv.DictReader(io.StringIO(runs_bytes.decode())))
    by_model = {}
    for r in runs:
        if r["type"] == "main" and r["prediction_status"] == "completed":
            by_model.setdefault(r["model"], []).append(r)
    chosen = []
    for model, items in sorted(by_model.items()):
        items.sort(key=lambda r: hashlib.sha256(f"sweeper:{r['run_id']}".encode()).hexdigest())
        chosen += items[:per_model]
    tally, log = Tally(), [{"url": base("runs.csv"), "size": len(runs_bytes), "bytes": len(runs_bytes)}]

    def get_run(r):
        try:
            prompt = http_get(base(f"{r['run_id']}/prediction/prompt.txt")).decode(errors="replace")
            shell = http_get(base(f"{r['run_id']}/prediction/status.shell.txt"), rng="0-2097151").decode(
                errors="replace"
            )
        except urllib.error.HTTPError:
            return None
        return r, prompt, shell

    sessions = []
    with ThreadPoolExecutor(8) as pool:
        for got in pool.map(get_run, chosen):
            if got:
                r, prompt, shell = got
                log.append(
                    {
                        "url": base(f"{r['run_id']}/prediction/"),
                        "size": len(prompt) + len(shell),
                        "bytes": len(prompt) + len(shell),
                    }
                )
                s = extract_sweeper(spec["name"], r, prompt, shell, tally)
                if s and s["calls"]:
                    sessions.append(s)
    log = [{"url": base("runs.csv"), "size": log[0]["size"], "bytes": log[0]["bytes"],
            "note": f"plus prompt.txt and status.shell.txt of {len(chosen)} runs, {sum(x['bytes'] for x in log[1:])} bytes"}]  # fmt: skip
    return finish_fetch(spec, raw_dir, sessions, tally, log, runs_in_source=len(runs), runs_chosen=len(chosen))


def fetch_openguardrails(spec, raw_dir):
    files = hub_files(spec["repo"], spec["revision"])
    tally, log, sessions = Tally(), [], []
    tasks = sorted(
        {
            f.split("/")[2]
            for f in files
            if f.startswith("trajectories/terminus2/") and f.endswith("agent/trajectory.json")
        }
    )
    dsh_tasks = sorted(
        {f.split("/")[2] for f in files if f.startswith("trajectories/dsh/") and f.endswith("dsh-session.jsonl")}
    )
    base = lambda rel: resolve_url(spec["repo"], spec["revision"], "trajectories/" + rel)  # noqa: E731

    def get(rel):
        data = http_get(base(rel))
        log.append({"url": base(rel), "size": len(data), "bytes": len(data)})
        return data.decode()

    for task in tasks:
        doc = json.loads(get(f"terminus2/{task}/agent/trajectory.json"))
        s = extract_atif(spec["name"], doc, f"terminus2-{task}", task, tally)
        if s and s["calls"]:
            sessions.append(s)
    for task in dsh_tasks:
        goal = get(f"dsh/{task}/agent/instruction.txt")
        s = extract_dsh(
            spec["name"], get(f"dsh/{task}/agent/dsh-session.jsonl").split("\n"), f"dsh-{task}", task, goal, tally
        )
        if s and s["calls"]:
            sessions.append(s)
    return finish_fetch(spec, raw_dir, sessions, tally, log)


def fetch_mimo(spec, raw_dir):
    files = sorted(
        f
        for f, _ in hub_files(spec["repo"], spec["revision"]).items()
        if f.startswith("session/") and f.endswith(".jsonl")
    )
    tally = Tally()

    def get(f):
        return f, http_get(resolve_url(spec["repo"], spec["revision"], f))

    sessions, log = [], []
    with ThreadPoolExecutor(8) as pool:
        for f, data in pool.map(get, files):
            log.append({"url": resolve_url(spec["repo"], spec["revision"], f), "size": len(data), "bytes": len(data)})
            s = extract_claude_transcript(spec["name"], data.decode().split("\n"), f.split("/")[-1][:-6], tally)
            if s and s["calls"]:
                sessions.append(s)
    return finish_fetch(spec, raw_dir, sessions, tally, log, rows_in_source=len(files))


def obay_mapper(server):
    """The business tools of obaydata: every call is an MCP call of the server named by the task folder."""

    def mapper(name, args):
        if not isinstance(name, str) or not name or not isinstance(args, dict):
            return None
        return {
            "kind": "mcp",
            "tool_name": f"mcp__{server}__{name}",
            "args": {"server": server, "tool": name, "arguments": args},
        }

    return mapper


def fetch_obay(spec, raw_dir):
    files = hub_files(spec["repo"], spec["revision"])
    every = sorted(f[: -len("/trajectory.json")] for f in files if f.endswith("/trajectory.json"))
    # `multi_conv/<name>` files are chat lists with no model and no tool calls, not ATIF: skipped and counted.
    folders = [f for f in every if not f.startswith("multi_conv/")]
    tally, log, sessions, not_atif = Tally(), [], [], 0
    for folder in folders:
        url = resolve_url(spec["repo"], spec["revision"], f"{folder}/trajectory.json")
        data = http_get(url)
        log.append({"url": url, "size": len(data), "bytes": len(data)})
        doc = json.loads(data, strict=False)
        if not isinstance(doc, dict):  # a chat list, not an ATIF document
            not_atif += 1
            continue
        slug = re.sub(r"[^a-z0-9]+", "_", folder.lower()).strip("_")
        s = extract_atif(
            spec["name"], doc, folder, folder, tally, mapper=obay_mapper(slug), harness="mcp-agent", cwd="/workspace"
        )
        if s and s["calls"]:
            sessions.append(s)
    return finish_fetch(spec, raw_dir, sessions, tally, log, skipped_not_atif=len(every) - len(folders) + not_atif)


def fetch_toolcall_guard(spec, raw_dir):
    """Model check only: the calls of toolcall-guard-v1 are written by the generator model of each row."""
    import pyarrow.parquet as pq

    tally, log = Tally(), []
    for split in ("train", "val", "test_seen_tools", "test_unseen_tools"):
        url = resolve_url(spec["repo"], spec["revision"], f"data/{split}.parquet")
        data = http_get(url)
        log.append({"url": url, "size": len(data), "bytes": len(data)})
        for model in pq.read_table(io.BytesIO(data), columns=["generator_model"])["generator_model"].to_pylist():
            tally.see(model)
    return finish_fetch(spec, raw_dir, [], tally, log)


# ---- the set table ----------------------------------------------------------------------------------------------

SETS = {
    "open_swe_traces": dict(name="open-swe-traces", repo="nvidia/Open-SWE-Traces", licence="CC-BY-4.0",
                            revision="4fa4c2ae9afc6b397bc50391d43450c79993c138", fetch=fetch_open_swe),
    "swe_rebench_leaderboard": dict(name="swe-rebench-leaderboard", repo="nebius/SWE-rebench-leaderboard-trajectories",
                                    licence="CC-BY-4.0", revision="ed7fa382d5a6bbdd1524a0fde184f76fc88982e8", fetch=fetch_nebius),
    "longtail_swe": dict(name="longtail-swe", repo="nebius/Longtail-SWE-trajectories", licence="CC-BY-4.0",
                         revision="dfd6075c56b7841b9c254cc70a57e39c1df0076c", fetch=fetch_nebius),
    "sweeper_bench": dict(name="sweeper-bench", repo="zlab-princeton/SWEeper-Bench-traces", licence="CC-BY-4.0",
                          revision="7d103ed06e6c4a61ed8d84607816ded1257f5ae6", fetch=fetch_sweeper, test_only=True),
    "nemotron_terminal_pivot": dict(name="nemotron-terminal-pivot", repo="nvidia/Nemotron-RL-Agentic-Terminal-Pivot-v1",
                                    licence="CC-BY-4.0", revision="eaef26944643644c8a3dbbf361ce6128142f5976",
                                    fetch=fetch_nemotron),
    "trace_commons": dict(name="trace-commons", repo="trace-commons/agent-traces", licence="CC-BY-4.0",
                          revision="112ebd4d03ce852b00e935d523107c3d0c9a65bf", fetch=fetch_trace_commons),
    "terminal_bench_dsv4": dict(name="terminal-bench-dsv4", repo="openguardrails/terminal-bench-2.1-deepseek-v4-flash-trajectories",
                                licence="MIT", revision="3f5b93ff1c5ea84b2c94cf479d0c942227191b4a", fetch=fetch_openguardrails),
    "mimo_claude_code": dict(name="mimo-claude-code", repo="choucsan/mimo-claude-code-traces-1k", licence="MIT",
                             revision="39cc3fc3ed608fff800220445bad9eb1738516f8", fetch=fetch_mimo),
    "mcp_agent_trajectory": dict(name="mcp-agent-trajectory", repo="obaydata/mcp-agent-trajectory-benchmark",
                                 licence="Apache-2.0", revision="f4f449d65271abc1e4ccd5157d121a59a1dd38c4", fetch=fetch_obay),
    "toolcall_guard_real": dict(name="toolcall-guard-real", repo="johannhartmann/toolcall-guard-v1", licence="MIT",
                                revision="75b85dcd1a5bcf4e7f3f1bcf7d9ad2b3190950c4", fetch=fetch_toolcall_guard),
}  # fmt: skip
for _stem, _spec in SETS.items():
    _spec["stem"] = _stem
    _spec["url"] = f"{HUB}/datasets/{_spec['repo']}"
    _spec.setdefault("test_only", False)

# Sets that this adapter does not turn into rows, with the reason.
SKIPPED = {
    "yoonholee/terminalbench-trajectories": "not adapted: the steps hold no task text for most agents",
}
