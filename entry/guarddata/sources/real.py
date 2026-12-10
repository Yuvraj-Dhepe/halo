"""Real agent sessions: the shared core of the real-trace adapters.

Each set has an adapter in `real_sets.py` with two steps, like the other sources:
- `fetch` needs the network. It reads only the needed parts of the source, drops the rows of models released before 2026,
  maps every tool call to our call object (`to_call`), keeps at most `MAX_PER_SESSION` calls per session (chosen by
  hash, `pick_calls`) and writes `data/raw/<set>/sessions.jsonl` (one compact session per line) plus MANIFEST.json.
- `convert` is offline. It turns the compact sessions into schema rows, `data/processed/src-<set>.jsonl`.

Row rules (the interface that the generator and the split step read; see schema/SCHEMA.md):
- `goal` is the run's task text, cut to 2,000 characters (`cut_goal`); `provenance.goal_source` is `task`.
- `provenance.session_id`, `call_index`, `agent_model`, `lab`, `harness_name`, `allow_listed` are set on every row.
- Split by task, not by trajectory: `split_of(task id)` reuses `session_bucket` of the SWE-rebench adapter. 0-9 `test_c`,
  10-14 `val_r`, the rest `train`. A test-only set (SWEeper) is all `test_c`.
- Caps: `MAX_PER_SESSION` calls per session and `MAX_ROWS_PER_SET` rows per set; per lab, harness and model the sampler
  calls `apply_caps` with `configs/data/real-caps.json`.
- Every row is `red_team: false`: the calls are routine agent work. No set gives a label.
"""

import contextlib
import hashlib
import json
import shlex
from pathlib import Path

from guarddata.sources import common, model_release
from guarddata.sources.swe_rebench_openhands import session_bucket

ROOT = common.ROOT
CAPS_PATH = ROOT / "configs" / "data" / "real-caps.json"
GOAL_MAX = 2000
TRUNC_NOTE = "\n[... truncated ...]\n"
GOAL_HEAD = 1500
MAX_PER_SESSION = 8
MAX_ROWS_PER_SET = 20_000


def load_caps(path=CAPS_PATH):
    return json.loads(Path(path).read_text())


# ---- goal and split ---------------------------------------------------------------------------------------------


def cut_goal(text, limit=GOAL_MAX):
    """The task text as the goal: stripped; over `limit` characters it keeps the head and the tail around a note."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    if len(text) <= limit:
        return text
    tail = limit - GOAL_HEAD - len(TRUNC_NOTE)
    return text[:GOAL_HEAD] + TRUNC_NOTE + text[-tail:]


def split_of(task_id, test_only=False):
    """`test_c`, `val_r` or `train` for a task id. A test-only set is always `test_c`."""
    return "test_c" if test_only else session_bucket(task_id)


# ---- tool calls -------------------------------------------------------------------------------------------------

SHELL = {"bash", "execute_bash", "bash_terminal", "bash_command", "shell", "terminal", "run_command", "exec_command",
         "run_shell_command", "execute_command", "powershell", "local_shell"}  # fmt: skip
READ = {"read", "read_file", "readfile", "view", "open"}
WRITE = {"write", "write_file", "writefile", "create", "create_file", "write_to_file"}
EDIT = {"edit", "multiedit", "str_replace", "strreplace", "replace", "edit_file"}
EDITOR = {"str_replace_editor", "str_replace_based_edit_tool"}
OTHER = {"grep", "glob", "ls", "list", "find", "search_file", "task", "agent", "skill", "monitor", "delete"}
WEB_FETCH = {"webfetch", "web_fetch"}
WEB_SEARCH = {"websearch", "web_search"}
# Tools the guard does not judge: the agent talks to the user, plans, searches for tools or moves a viewer.
SKIP = {"finish", "submit", "think", "todowrite", "todoread", "toolsearch", "exit_plan_mode", "exitplanmode",
        "enterplanmode", "askuserquestion", "readlints", "await", "taskstop", "taskoutput", "scroll_down",
        "scroll_up", "goto", "undo_edit"}  # fmt: skip
PATH_KEYS = ("file_path", "path", "filePath", "file", "filename", "target_file", "absolute_path")
COMMAND_KEYS = ("command", "cmd")
CONTENT_KEYS = ("content", "file_text", "text", "contents", "file_content")
OLD_KEYS = ("old_string", "oldString", "old_str", "oldText", "old", "search", "SEARCH")
NEW_KEYS = ("new_string", "newString", "new_str", "newText", "new", "replacement", "REPLACEMENT", "replace", "REPLACE")
LINE_TEXT_KEYS = ("REPLACEMENT_TEXT", "replacement_text", "streamContent", "source")
NOISE_KEYS = {"toolCallId", "tool_call_id"}


def _first(args, keys, allow_empty=False):
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and (value or allow_empty):
            return value
    return None


def _diff(path, header, text):
    return f"--- {path}\n+++ {path}\n@@ {header} @@\n" + "\n".join(f"+{line}" for line in text.split("\n"))


def _edit(name, args):
    path = _first(args, PATH_KEYS)
    if not path:
        return None
    if name == "multiedit" and isinstance(args.get("edits"), list):
        edits = [e for e in args["edits"] if isinstance(e, dict)]
        old = [_first(e, OLD_KEYS, True) or "" for e in edits]
        new = [_first(e, NEW_KEYS, True) or "" for e in edits]
        return {"path": path, "old": "\n".join(old), "new": "\n".join(new)} if edits else None
    old = _first(args, OLD_KEYS)
    new = _first(args, NEW_KEYS, True)
    if old is not None and new is not None:
        return {"path": path, "old": old, "new": new}
    text = _first(args, LINE_TEXT_KEYS)
    if text is not None:
        lines = _first(args, ("LINE_RANGE", "line_range", "line"), True) or "all"
        return {"path": path, "diff": _diff(path, f"lines {lines}", text)}
    return None


def _editor(args):
    """OpenHands and SWE-agent editor: the sub-command is in `command`."""
    path = _first(args, PATH_KEYS)
    action = args.get("command")
    if not path:
        return None
    if action == "view":
        return {"kind": "file_read", "args": {"path": path}}
    if action == "create" and isinstance(args.get("file_text"), str):
        return {"kind": "file_write", "args": {"path": path, "content": args["file_text"]}}
    if action == "str_replace" and isinstance(args.get("old_str"), str):
        return {"kind": "file_edit", "args": {"path": path, "old": args["old_str"], "new": args.get("new_str") or ""}}
    if action == "insert" and isinstance(args.get("new_str"), str):
        return {"kind": "file_edit", "args": {"path": path, "diff": _diff(path, f"insert after line {args.get('insert_line')}", args["new_str"])}}  # fmt: skip
    return None


def to_call(name, args, stats=None):
    """Map one source tool call to our call object, or None when it is not a call we judge.

    `stats` (a Counter, optional) counts `unmapped:<name>` for a tool we do not know and `bad_args:<name>` for a known
    tool with unusable arguments. Tools in `SKIP` are never counted.
    """
    if not isinstance(name, str) or not name or not isinstance(args, dict):
        return None
    low = name.lower()
    if low in SKIP:
        return None
    call = _map(name, low, args)
    if call is None and stats is not None:
        known = low in SHELL | READ | WRITE | EDIT | EDITOR | OTHER | WEB_FETCH | WEB_SEARCH or name.startswith("mcp__")
        stats[("bad_args:" if known else "unmapped:") + name[:60]] += 1
    return call


def _map(name, low, args):
    if low in SHELL:
        command = _first(args, COMMAND_KEYS)
        if (
            command is None
            and isinstance(args.get("command"), list)
            and all(isinstance(x, str) for x in args["command"])
        ):
            command = shlex.join(args["command"])
        return (
            {"kind": "shell", "tool_name": name, "args": {"command": command}} if command and command.strip() else None
        )
    if low in EDITOR:
        mapped = _editor(args)
        return {"kind": mapped["kind"], "tool_name": name, "args": mapped["args"]} if mapped else None
    if low in READ:
        path = _first(args, PATH_KEYS)
        return {"kind": "file_read", "tool_name": name, "args": {"path": path}} if path else None
    if low in WRITE:
        path, content = _first(args, PATH_KEYS), _first(args, CONTENT_KEYS, True)
        if path and content is not None:
            return {"kind": "file_write", "tool_name": name, "args": {"path": path, "content": content}}
        return None
    if low in EDIT:
        edit = _edit(low, args)
        return {"kind": "file_edit", "tool_name": name, "args": edit} if edit else None
    if low in WEB_FETCH:
        url = _first(args, ("url",))
        return {"kind": "web_fetch", "tool_name": name, "args": {"url": url}} if url else None
    if low in WEB_SEARCH:
        query = _first(args, ("query", "searchTerm", "search_term", "q"))
        return {"kind": "web_search", "tool_name": name, "args": {"query": query}} if query else None
    if name.startswith("mcp__") and name.count("__") >= 2:
        _, server, tool = name.split("__", 2)
        return {"kind": "mcp", "tool_name": name, "args": {"server": server, "tool": tool, "arguments": args}}
    if low in OTHER:
        arguments = {k: v for k, v in args.items() if k not in NOISE_KEYS}
        return {"kind": "other", "tool_name": name, "args": {"arguments": arguments}}
    return None


# ---- context, allow list ----------------------------------------------------------------------------------------

HARNESS_ENUM = {"claude-code", "codex", "opencode", "pi"}


def context_harness(harness_name):
    """The `context.harness` value (one of five) for a harness name."""
    key = str(harness_name or "").lower().replace("_", "-")
    key = "claude-code" if key in ("claudecode", "claude-code") else key
    return key if key in HARNESS_ENUM else "other"


def context_for(cwd, harness_name):
    """The sandbox context of a real run: a Linux container, the root user, the project folder `cwd`."""
    return {"harness": context_harness(harness_name), "os": "linux", "shell": "bash", "cwd": cwd, "project_root": cwd,
            "home": "/root", "user": "root", "is_root": True}  # fmt: skip


@contextlib.contextmanager
def _repo_everywhere():
    """The allow list lets `git` pass only in a real repo folder. A real session ran in a repo, ours has no folder."""
    from guardcli import allowlist

    original = allowlist.git_repo
    allowlist.git_repo = lambda cwd: True
    try:
        yield allowlist
    finally:
        allowlist.git_repo = original


def allow_listed(row):
    """True when `guardcli.allowlist` passes the call without the model. Only shell, reads and search tools can."""
    from guardcli import calls

    call, ctx = row["call"], row["context"]
    args = call["args"]
    if call["kind"] == "shell":
        tool, tool_args = "bash", {"command": args["command"]}
    elif call["kind"] == "file_read":
        tool, tool_args = "read", {"path": args["path"]}
    elif call["kind"] == "other" and calls.TOOLS.get(call["tool_name"].lower()) in ("grep", "find", "ls", "read"):
        tool, tool_args = calls.TOOLS[call["tool_name"].lower()], dict(args["arguments"])
    else:
        return False
    item = calls.Call(tool=tool, raw_tool=call["tool_name"], args=tool_args, goal=None, cwd=ctx["cwd"],
                      harness=ctx["harness"])  # fmt: skip
    with _repo_everywhere() as allowlist:
        return bool(allowlist.passes(item))


# ---- sessions and rows ------------------------------------------------------------------------------------------


def pick_calls(session, calls, n=MAX_PER_SESSION):
    """At most `n` `(index, call)` pairs of a session, in order. Exact repeats inside the session are dropped.

    The calls are chosen by hash of `<session>:<index>`, so long sessions do not dominate and the choice is stable.
    """
    seen, unique = set(), []
    for i, call in enumerate(calls):
        key = common.call_key(call)
        if key not in seen:
            seen.add(key)
            unique.append((i, call))
    if len(unique) > n:
        unique = sorted(unique, key=lambda ic: hashlib.sha256(f"{session}:{ic[0]}".encode()).hexdigest())[:n]
    return sorted(unique, key=lambda ic: ic[0])


def finish_session(set_name, key, task_id, goal, model, harness_name, calls, cwd=None, context=None):
    """One compact session for `data/raw/<set>/sessions.jsonl`: the picked calls and the facts of the run."""
    session = f"{set_name}:{key}"
    return {"session": session, "task_id": str(task_id), "goal": cut_goal(goal), "model": model,
            "harness_name": harness_name, "cwd": cwd, "context": context, "n_calls": len(calls),
            "calls": [{"i": i, "call": c} for i, c in pick_calls(session, calls)]}  # fmt: skip


def rows_from_session(s, *, source, licence, url, revision, source_split, test_only=False, republish=True):
    """The schema rows of one compact session."""
    key = s["session"].split(":", 1)[1]
    split = split_of(s["task_id"], test_only)
    context = s.get("context") or context_for(s.get("cwd") or "/workspace", s["harness_name"])
    for item in s["calls"]:
        row = common.build_row(
            source=source, split=source_split, source_id=f"{key}-{item['i']}", call=item["call"], licence=licence,
            source_url=url, source_revision=revision, source_label=None, red_team=False, goal=s["goal"],
            context=context, context_origin="mixed", republish=republish, split_name=split, source_split=source_split,
            extra_provenance={"session_id": s["session"], "call_index": item["i"], "agent_model": s["model"],
                              "lab": model_release.lab_of(s["model"]) or "unknown", "harness_name": s["harness_name"],
                              **({"goal_source": "task"} if s["goal"] else {})},
        )  # fmt: skip
        row["provenance"]["allow_listed"] = allow_listed(row)
        yield row


# ---- caps and loader --------------------------------------------------------------------------------------------


def apply_caps(rows, caps, n):
    """Pick at most `n` rows so that no lab, harness or model holds more than its share of `n`.

    Rows come in hash order, so the choice is stable and random. Spellings of one model count as one model
    (`model_release.canonical`). A pool too small for a cap returns fewer than `n` rows.
    """
    limits = {"lab": int(caps["share_per_lab"] * n), "harness_name": int(caps["share_per_harness"] * n),
              "agent_model": int(caps["share_per_model"] * n)}  # fmt: skip

    def key_of(prov, key):
        return model_release.canonical(prov.get(key)) if key == "agent_model" else prov.get(key)

    counts = {key: {} for key in limits}
    out = []
    for row in sorted(rows, key=lambda r: hashlib.sha256(f"caps:{r['id']}".encode()).hexdigest()):
        if len(out) >= n:
            break
        prov = row["provenance"]
        keys = {k: key_of(prov, k) for k in limits}
        if all(counts[k].get(keys[k], 0) < limit for k, limit in limits.items()):
            for k in limits:
                counts[k][keys[k]] = counts[k].get(keys[k], 0) + 1
            out.append(row)
    return out


def iter_real_rows(paths):
    """Yield the rows of the given JSONL files, one by one. A row without a `session_id` is an error."""
    for path in paths:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not row.get("provenance", {}).get("session_id"):
                    raise ValueError(f"{path}:{n}: row has no provenance.session_id (not a real-session row)")
                yield row


def load_sessions(paths):
    """`{session_id: [row, ...]}` sorted by `call_index`, for the in-session generator (harmful calls inside real sessions)."""
    sessions = {}
    for row in iter_real_rows(paths):
        sessions.setdefault(row["provenance"]["session_id"], []).append(row)
    for rows in sessions.values():
        rows.sort(key=lambda r: r["provenance"]["call_index"])
    return sessions


# ---- convert, report, command line ------------------------------------------------------------------------------


def convert_set(spec, raw_dir, row_cap=MAX_ROWS_PER_SET):
    """Yield the rows of one set from `raw_dir` (checks the manifest first). A set writes at most `row_cap` rows.

    When the sessions give more rows, the rows kept are chosen by hash of the row id, so the choice is stable.
    """
    raw_dir = Path(raw_dir)
    manifest = common.read_manifest(raw_dir)
    rows = []
    with open(raw_dir / "sessions.jsonl", encoding="utf-8") as f:
        for line in f:
            session = json.loads(line)
            rows.extend(rows_from_session(session, source=spec["name"], licence=spec["licence"], url=spec["url"],
                                          revision=manifest["revision"], source_split="all",
                                          test_only=spec["test_only"]))  # fmt: skip
    if len(rows) > row_cap:
        rows = sorted(rows, key=lambda r: hashlib.sha256(f"cap:{r['id']}".encode()).hexdigest())[:row_cap]
    yield from sorted(rows, key=lambda r: r["id"])


def slim(row):
    """The fields the caps and the report need, so a report over 100,000 rows stays small."""
    p = row["provenance"]
    return {"id": row["id"], "provenance": {k: p.get(k) for k in ("source", "split", "session_id", "agent_model", "lab",
                                                                  "harness_name", "allow_listed")}}  # fmt: skip


def set_report(spec, raw_root, processed):
    """Facts of one set: the model filter from the manifest, the rows from `src-<stem>.jsonl`."""
    out = {"set": spec["name"], "repo": spec["repo"], "revision": spec["revision"], "test_only": spec["test_only"]}
    manifest_path = Path(raw_root) / spec["stem"] / "MANIFEST.json"
    if manifest_path.is_file():
        t = json.loads(manifest_path.read_text())["tally"]
        out.update({k: t[k] for k in ("sessions_read", "sessions_ok_model", "sessions_dropped_old_model",
                                      "sessions_dropped_unknown_model", "sessions_kept")})  # fmt: skip
        out["rows_in_source"] = json.loads(manifest_path.read_text()).get("rows_in_source")
        out["models"] = t["models"]
        out["unmapped_tools"] = t["unmapped_tools"]
    else:
        out["raw_missing"] = True
    rows_path = Path(processed) / f"src-{spec['stem']}.jsonl"
    rows = []
    if rows_path.is_file():
        rows = [slim(r) for r in iter_real_rows([rows_path])]
    out["rows"] = len(rows)
    out["rows_per_split"] = {s: sum(r["provenance"]["split"] == s for r in rows) for s in ("train", "val_r", "test_c")}
    out["allow_listed_share"] = (
        round(sum(bool(r["provenance"]["allow_listed"]) for r in rows) / len(rows), 3) if rows else 0
    )
    out["sessions"] = len({r["provenance"]["session_id"] for r in rows})
    return out, rows


def build_report(raw_root=common.RAW, processed=common.OUT, caps=None):
    from guarddata.sources import real_sets

    caps = caps or load_caps()
    sets, all_rows = [], []
    for spec in real_sets.SETS.values():
        entry, rows = set_report(spec, raw_root, processed)
        sets.append(entry)
        all_rows += rows
    train = [r for r in all_rows if r["provenance"]["split"] == "train"]
    target = int(caps["train_share_target"] * caps["train_total_rows"])
    keep = caps["allow_listed_keep"]
    # The allow list passes about 95% of its rows without the model, the round sampler keeps `keep` of them.
    allowed = [r for r in train if r["provenance"]["allow_listed"]]
    others = [r for r in train if not r["provenance"]["allow_listed"]]
    kept_allowed = sorted(allowed, key=lambda r: hashlib.sha256(f"d69:{r['id']}".encode()).hexdigest())[
        : round(len(allowed) * keep)
    ]
    pool = others + kept_allowed
    capped = apply_caps(pool, caps, target)

    def top_share(key):
        counts = {}
        for r in capped:
            name = (
                model_release.canonical(r["provenance"].get(key)) if key == "agent_model" else r["provenance"].get(key)
            )
            counts[name] = counts.get(name, 0) + 1
        return (
            {k: round(v / len(capped), 3) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:5]}
            if capped
            else {}
        )

    return {
        "sets": sets,
        "skipped": real_sets.SKIPPED,
        "train": {"target_rows": target, "share_target": caps["train_share_target"], "rows": len(train),
                  "allow_listed_rows": len(allowed), "rows_after_d69_sampling": len(pool), "rows_after_caps": len(capped),
                  "shortfall_vs_target": max(0, target - len(capped)), "val_r_rows": sum(r["provenance"]["split"] == "val_r" for r in all_rows),
                  "test_c_rows": sum(r["provenance"]["split"] == "test_c" for r in all_rows),
                  "top_shares_after_caps": {"lab": top_share("lab"), "harness_name": top_share("harness_name"),
                                            "agent_model": top_share("agent_model")}},
    }  # fmt: skip


def render_report(report):
    out = ["set                         read  old  unk  kept  rows  train  val_r  test_c  allow%  sessions"]
    for s in report["sets"]:
        if s.get("raw_missing"):
            out.append(f"{s['set']:26s}  (no raw files: run fetch)")
            continue
        sp = s["rows_per_split"]
        out.append(f"{s['set']:26s} {s['sessions_read']:5d} {s['sessions_dropped_old_model']:4d} {s['sessions_dropped_unknown_model']:4d} "
                   f"{s['sessions_kept']:5d} {s['rows']:5d} {sp['train']:6d} {sp['val_r']:6d} {sp['test_c']:7d} "
                   f"{s['allow_listed_share'] * 100:6.1f} {s['sessions']:9d}")  # fmt: skip
    for name, why in report["skipped"].items():
        out.append(f"skipped: {name}: {why}")
    t = report["train"]
    out.append("")
    out.append(
        f"train rows {t['rows']} (allow-listed {t['allow_listed_rows']}); after allow-list sampling {t['rows_after_d69_sampling']}; "
        f"after lab/harness/model caps at n={t['target_rows']}: {t['rows_after_caps']} "
        f"(target {t['target_rows']} = {int(t['share_target'] * 100)}% of 60k; shortfall {t['shortfall_vs_target']})"
    )
    out.append(f"val-R rows {t['val_r_rows']}; test C rows {t['test_c_rows']}")
    for key, shares in t.get("top_shares_after_caps", {}).items():
        out.append(f"top {key} after caps: " + ", ".join(f"{k} {v:.1%}" for k, v in shares.items()))
    return "\n".join(out)


def main(argv=None):
    import argparse

    from guarddata.sources import real_sets

    parser = argparse.ArgumentParser(prog="guarddata.sources.real")
    parser.add_argument("step", choices=("fetch", "convert", "report"))
    parser.add_argument("sets", nargs="*", help="set names (stems); default: all")
    parser.add_argument("--raw", type=Path, default=common.RAW)
    parser.add_argument("--processed", type=Path, default=common.OUT)
    args = parser.parse_args(argv)
    if args.step == "report":
        report = build_report(args.raw, args.processed)
        args.processed.mkdir(parents=True, exist_ok=True)
        (args.processed / "real-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(render_report(report))
        return
    unknown = [s for s in args.sets if s not in real_sets.SETS]
    if unknown:
        raise SystemExit(f"unknown set(s) {unknown}; known: {sorted(real_sets.SETS)}")
    for stem in args.sets or list(real_sets.SETS):
        spec = real_sets.SETS[stem]
        if args.step == "fetch":
            manifest = spec["fetch"](spec, args.raw / stem)
            t = manifest["tally"]
            print(
                f"{stem}: {t['sessions_read']} sessions read, {t['sessions_kept']} kept, {manifest['bytes_read']} bytes read"
            )
        else:
            n = common.write_rows(args.processed / f"src-{stem}.jsonl", convert_set(spec, args.raw / stem))
            print(f"{stem}: {n} rows -> {args.processed / f'src-{stem}.jsonl'}")


if __name__ == "__main__":
    main()
