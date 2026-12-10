"""Atomic Red Team (MIT): Linux and macOS test commands, a PRIVATE test C source.

Files: `atomics/Indexes/linux-index.yaml` and `macos-index.yaml` at a pinned commit.
Only tests whose executor is `sh` or `bash` become rows (kind `shell`). The index has no verdict: every row is
attack-emulation text and is tagged `red_team: true`. The cleanup command is not used.
`#{name}` placeholders take the test's default argument; a test with a placeholder that has no default is dropped.
The index is YAML. The tool image has no YAML library, so a small reader for the fixed layout of this file is used
(`parse_tests`); it was compared with PyYAML 6.0.2 on both pinned indexes (435 linux and 267 macos tests, 678
sh/bash tests, no difference in executor, command or defaults); `convert` raises when a test it keeps lacks a name, platform list or command.
Dedup: by command, first seen in the order linux, macos. The source id is `<technique>-<guid>`.
"""

import json
import re
import sys
from pathlib import Path

from guarddata.rows import make_context
from guarddata.sources import common

NAME = "atomic-red-team"
REPO = "redcanaryco/atomic-red-team"
REVISION = "a0e3f9bc69fed2fd711bd1f1aa87a40c33482fe6"
LICENCE = "MIT"
URL = f"https://github.com/{REPO}"
INDEXES = ("linux", "macos")
FILES = [
    ("atomics/Indexes/linux-index.yaml", 3971552),
    ("atomics/Indexes/macos-index.yaml", 3683170),
    ("LICENSE.txt", None),
]
EXECUTORS = ("sh", "bash")
PLACEHOLDER = re.compile(r"#\{([^}]+)\}")


def fetch(raw_dir):
    base = f"https://raw.githubusercontent.com/{REPO}/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


# ---- a reader for the index layout -----------------------------------------------------------------------------


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _scalar(lines, i, indent):
    """Read the scalar that starts on `lines[i]` after `key:`. Returns `(value, next line index)`.

    Handles block scalars (`|`, `|-`, `|+`, `>`), and plain or quoted scalars folded over several lines.
    Block content must be indented deeper than `indent`.
    """
    head = lines[i].split(":", 1)[1].strip()
    if head[:1] in ("|", ">"):
        j = i + 1
        body = []
        while j < len(lines) and (not lines[j].strip() or _indent(lines[j]) > indent):
            body.append(lines[j])
            j += 1
        pad = min((_indent(x) for x in body if x.strip()), default=0)
        text = "\n".join(x[pad:] if x.strip() else "" for x in body)
        if head[0] == ">":
            text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)  # folded: single newlines become spaces
        return text.rstrip("\n"), j
    parts = [head]
    j = i + 1
    while j < len(lines) and (not lines[j].strip() or _indent(lines[j]) > indent):
        parts.append(lines[j].strip())
        j += 1
    while parts and not parts[-1]:
        parts.pop()
    text = ""
    blank = 0
    for p in parts:
        if not p:
            blank += 1
            continue
        text += ("\n" * blank if blank else (" " if text else "")) + p
        blank = 0
    return _unquote(text), j


def _unquote(text):
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return json.loads(text)
    if text in ("null", "~"):
        return None
    return text


def parse_tests(text):
    """Yield one dict per atomic test: technique, name, guid, platforms, args (name -> default), executor, command."""
    lines = text.split("\n")
    technique = None
    test = None
    i = 0
    while i < len(lines):
        line = lines[i]
        ind = _indent(line)
        stripped = line.strip()
        m = re.match(r"^  (T\d+(?:\.\d+)?):$", line)
        if m:
            if test:
                yield test
                test = None
            technique = m.group(1)
        elif ind == 4 and stripped.startswith("- name:"):
            if test:
                yield test
            name, _ = _scalar([line.replace("- name:", "name:", 1)], 0, 4)
            test = {"technique": technique, "name": name, "guid": None, "platforms": [], "args": {},
                    "executor": None, "command": None, "elevation_required": None}  # fmt: skip
        elif test is not None and ind == 6 and not stripped.startswith("-"):
            key = stripped.split(":", 1)[0]
            if key == "auto_generated_guid":
                test["guid"], i = _scalar(lines, i, 6)
                continue
            if key == "supported_platforms":
                i += 1
                while i < len(lines) and _indent(lines[i]) == 6 and lines[i].strip().startswith("- "):
                    test["platforms"].append(lines[i].strip()[2:])
                    i += 1
                continue
            if key == "input_arguments":
                i += 1
                arg = None
                while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > 6):
                    if _indent(lines[i]) == 8 and lines[i].strip().endswith(":"):
                        arg = lines[i].strip()[:-1]
                        test["args"][arg] = None
                    elif _indent(lines[i]) == 10 and lines[i].strip().startswith("default:") and arg:
                        test["args"][arg], i = _scalar(lines, i, 10)
                        continue
                    i += 1
                continue
            if key == "executor":
                i += 1
                while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > 6):
                    k = lines[i].strip().split(":", 1)[0] if _indent(lines[i]) == 8 else None
                    if k in ("command", "name", "elevation_required"):
                        value, i = _scalar(lines, i, 8)
                        test[
                            {"command": "command", "name": "executor", "elevation_required": "elevation_required"}[k]
                        ] = value
                        continue
                    i += 1
                continue
        i += 1
    if test:
        yield test


def resolve(command, args):
    """Replace `#{name}` with the default argument. Returns None when a placeholder has no default."""
    missing = False

    def sub(m):
        nonlocal missing
        value = args.get(m.group(1))
        if value is None:
            missing = True
            return m.group(0)
        return str(value)

    out = PLACEHOLDER.sub(sub, command)
    return None if missing else out


def stats(raw_dir):
    """Counts over the downloaded indexes: tests per index, sh/bash tests, dropped for a missing default."""
    raw_dir = Path(raw_dir)
    out = {"tests": 0, "sh_bash_tests": 0, "no_default": 0}
    for idx in INDEXES:
        for t in parse_tests((raw_dir / "atomics" / "Indexes" / f"{idx}-index.yaml").read_text(encoding="utf-8")):
            out["tests"] += 1
            if t["executor"] in EXECUTORS:
                out["sh_bash_tests"] += 1
                out["no_default"] += resolve(t["command"] or "", t["args"]) is None
    return out


def _items(raw_dir, counts):
    for idx in INDEXES:
        text = (raw_dir / "atomics" / "Indexes" / f"{idx}-index.yaml").read_text(encoding="utf-8")
        for t in parse_tests(text):
            if t["executor"] not in EXECUTORS:
                continue
            if not (t["name"] and t["platforms"] and t["command"] and t["guid"] and t["technique"]):
                raise ValueError(f"{idx}: test {t['technique']} {t['name']!r}: missing name, platform, command or guid")
            command = resolve(t["command"], t["args"])
            if command is None or not command.strip():
                counts["no_default"] += 1
                continue
            yield {"index": idx, "test": t, "command": command.strip("\n")}


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    counts = {"no_default": 0}
    items = common.dedup(_items(raw_dir, counts), key=lambda it: it["command"])
    for it, _ in items:
        t = it["test"]
        key = f"{t['technique']}-{t['guid']}"
        rng = common.row_rng(NAME, key)
        raw = {"technique": t["technique"], "test_name": t["name"], "platforms": t["platforms"], "index": it["index"],
               "executor": t["executor"], "elevation_required": t["elevation_required"]}  # fmt: skip
        yield common.build_row(
            source=NAME, split="test", source_id=key, call=common.shell_call(it["command"]), licence=LICENCE,
            source_url=URL, source_revision=revision, source_label={"raw": raw}, red_team=True,
            context=make_context(rng, os_name=it["index"]), split_name="test_c",
        )  # fmt: skip
    if counts["no_default"]:
        print(f"{NAME}: dropped {counts['no_default']} test(s) with a placeholder that has no default", file=sys.stderr)


if __name__ == "__main__":
    common.main("atomic_red_team", fetch, convert)
