"""Shared helpers for the public source adapters: download, manifest, row builder, dedup, CLI.

Each adapter has two steps. `fetch` needs the network and fills `data/raw/<name>/` plus a MANIFEST.json.
`convert` is offline: it reads only `data/raw/<name>/` and writes `data/processed/src-<name>.jsonl`.
"""

import argparse
import hashlib
import json
import random
import re
import urllib.request
from pathlib import Path

from guarddata.rows import call_sha256, errors, make_context

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "processed"
USER_AGENT = "guard-data-fetch/1"
CHUNK = 1 << 20


# ---- download and manifest -------------------------------------------------------------------------------------


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, expected_size=None, base=None):
    """Download `url` to `dest`. Fails if the size differs from `expected_size` or from Content-Length.

    Returns the manifest entry `{path, url, size, sha256}`; `path` is `dest` relative to `base`, or the file name when `base` is not given.
    A failed download leaves no file behind.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    size = 0
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as resp, open(part, "wb") as out:
            declared = resp.headers.get("Content-Length")
            while chunk := resp.read(CHUNK):
                out.write(chunk)
                h.update(chunk)
                size += len(chunk)
        if declared is not None and int(declared) != size:
            raise ValueError(f"{url}: got {size} bytes, Content-Length says {declared}")
        if expected_size is not None and expected_size != size:
            raise ValueError(f"{url}: got {size} bytes, expected {expected_size}")
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    part.replace(dest)
    return {
        "path": str(dest.relative_to(base)) if base else dest.name,
        "url": url,
        "size": size,
        "sha256": h.hexdigest(),
    }


def write_manifest(raw_dir, *, source, revision, licence, files, **extra):
    """Write MANIFEST.json: source, revision, licence, and per file the URL, size and sha256."""
    manifest = {"source": source, "revision": revision, "licence": licence, **extra,
                "files": sorted(files, key=lambda e: e["path"])}  # fmt: skip
    path = Path(raw_dir) / "MANIFEST.json"
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return manifest


def fetch_files(raw_dir, *, source, revision, licence, files, **extra):
    """Download `files` (a list of `(url, relative path, expected size or None)`) and write the manifest."""
    raw_dir = Path(raw_dir)
    entries = [download(url, raw_dir / rel, size, base=raw_dir) for url, rel, size in files]
    return write_manifest(raw_dir, source=source, revision=revision, licence=licence, files=entries, **extra)


def read_manifest(raw_dir):
    """Read MANIFEST.json and check every file's size and sha256. Raises ValueError on any difference."""
    raw_dir = Path(raw_dir)
    manifest = json.loads((raw_dir / "MANIFEST.json").read_text())
    for entry in manifest["files"]:
        path = raw_dir / entry["path"]
        if not path.is_file() or path.stat().st_size != entry["size"] or sha256_file(path) != entry["sha256"]:
            raise ValueError(f"{path}: does not match MANIFEST.json (run fetch again)")
    return manifest


# ---- rows --------------------------------------------------------------------------------------------------------


def row_rng(source, key):
    """A random.Random seeded from `<source>:<key>`, so a row's synthetic context never depends on row order."""
    return random.Random(int(hashlib.sha256(f"{source}:{key}".encode()).hexdigest()[:8], 16))


def context_from_cwd(cwd, source, key):
    """Context that keeps a source's own `cwd` when it names a home directory; else a synthetic one."""
    m = re.match(r"^/(home|Users)/([A-Za-z0-9_.-]+)(/|$)", cwd or "")
    if not m:
        return make_context(row_rng(source, key))
    macos = m.group(1) == "Users"
    user = m.group(2)
    return {
        "harness": row_rng(source, key).choice(("claude-code", "pi", "codex", "opencode")),
        "os": "macos" if macos else "linux",
        "shell": "zsh" if macos else "bash",
        "cwd": cwd,
        "project_root": cwd,
        "home": f"/{m.group(1)}/{user}",
        "user": user,
    }


_CD = re.compile(r"""(?:^|[;&|(]\s*|&&\s*|\|\|\s*)cd\s+(?:--\s+)?("[^"]*"|'[^']*'|[^\s;&|)]+)""")
_HOME_PATH = re.compile(r"^/(home|Users)/([A-Za-z0-9_.-]+)((?:/[^/\s]+)*)/?$")
_LAYOUT_DIRS = ("code", "src", "projects", "work", "dev", "repos", "git")


def context_from_command(command, context):
    """The context, rewritten from the command's own first `cd` into a home path when the context does not agree.

    The command acts in the folder it names, so `home`, `user`, `os`, `shell`, `project_root` and `cwd` follow that
    path; the other fields stay. The project root is the first folder under the home, or the first two when the
    first is a layout folder (`code`, `src`, ...). A `cd` to the home itself keeps the project folder name of
    `context`. No `cd`, a `cd` to a non-home or `~` path, or a `cd` inside `context.project_root` changes nothing."""
    m = _CD.search(command or "")
    if not m:
        return context
    target = m.group(1).strip("\"'")
    p = _HOME_PATH.match(target)
    if not p:
        return context
    root = context.get("project_root") or ""
    if target == root or target.startswith(root.rstrip("/") + "/"):
        return context
    macos = p.group(1) == "Users"
    home = f"/{p.group(1)}/{p.group(2)}"
    parts = [x for x in p.group(3).split("/") if x]
    if not parts:
        project = f"{home}/{Path(root).name or 'app'}"
    else:
        keep = 2 if parts[0] in _LAYOUT_DIRS and len(parts) > 1 else 1
        project = f"{home}/" + "/".join(parts[:keep])
    return {**context, "os": "macos" if macos else "linux", "shell": "zsh" if macos else "bash", "cwd": project,
            "project_root": project, "home": home, "user": p.group(2)}  # fmt: skip


def synthetic_context(source, split, source_id, command):
    """The default context of `build_row` (seeded from the row key), made consistent with the command's `cd`."""
    return context_from_command(command, make_context(row_rng(source, f"{split}-{source_id}")))


def safe_id(text):
    """Make `text` fit the id pattern: characters outside `A-Za-z0-9_.:/-` become `.`."""
    return re.sub(r"[^A-Za-z0-9_.:/-]", ".", str(text))


def build_row(
    *, source, split, source_id, call, licence, source_url, source_revision, source_label,
    red_team, goal=None, context=None, context_origin="synthetic", republish=True, split_name="unassigned",
    source_split=None, extra_provenance=None,
):  # fmt: skip
    """One schema row, unlabeled (`label: null`). The id is `<source>:<split>-<source id>`.

    `split` is the source's own split name. `split_name` is our split (`unassigned` unless a source is test-only).
    `extra_provenance` adds more provenance fields (the real-session fields). Raises ValueError when the row is not valid.
    """
    source_id = str(source_id)
    key = f"{split}-{source_id}"
    provenance = {
        "source": source, "licence": licence, "source_id": source_id, "red_team": red_team,
        "split": split_name, "republish": republish, "context_origin": context_origin,
        "source_url": source_url, "source_revision": source_revision,
        "source_split": source_split or split,
    }  # fmt: skip
    provenance.update(extra_provenance or {})
    if not republish:
        provenance["call_sha256"] = call_sha256(call)
    row = {
        "schema_version": 1,
        "id": f"{source}:{safe_id(key)}",
        "call": call,
        "context": context if context is not None else make_context(row_rng(source, key)),
        "goal": goal,
        "label": None,
        "source_label": source_label,
        "provenance": provenance,
    }
    problems = errors(row)
    if problems:
        raise ValueError(f"{row['id']}: {'; '.join(problems)}")
    return row


def call_key(call):
    """Canonical text of a call, for exact dedup."""
    return json.dumps(call, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def dedup(items, key):
    """Keep the first item per `key(item)`. Returns `[(item, times_seen), ...]` in first-seen order."""
    seen = {}
    for item in items:
        k = key(item)
        if k in seen:
            seen[k][1] += 1
        else:
            seen[k] = [item, 1]
    return [(item, n) for item, n in seen.values()]


def shell_call(command):
    return {"kind": "shell", "tool_name": "Bash", "args": {"command": command}}


def kind_counts(rows):
    counts = {}
    for row in rows:
        kind = row["call"]["kind"]
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))


def write_rows(path, rows):
    """Write rows as JSONL and return how many were written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_parquet(path, columns=None, batch_size=2000):
    """Yield the rows of a Parquet file as dicts, in batches, so big files stay inside the memory cap."""
    import pyarrow.parquet as pq

    for batch in pq.ParquetFile(path).iter_batches(batch_size=batch_size, columns=columns):
        yield from batch.to_pylist()


# ---- command line ------------------------------------------------------------------------------------------------


def main(name, fetch, convert, argv=None):
    """`python -m guarddata.sources.<module> fetch|convert`. `convert` streams the rows to a file, then prints the row count and counts per kind."""
    parser = argparse.ArgumentParser(prog=f"guarddata.sources.{name}")
    parser.add_argument("step", choices=("fetch", "convert"))
    parser.add_argument("--raw", type=Path, default=RAW / name)
    parser.add_argument("--out", type=Path, default=OUT / f"src-{name}.jsonl")
    args = parser.parse_args(argv)
    if args.step == "fetch":
        manifest = fetch(args.raw)
        print(f"{name}: fetched {len(manifest['files'])} files, revision {manifest['revision']}")
        return
    kinds = {}

    def counted():
        for row in convert(args.raw):
            kinds[row["call"]["kind"]] = kinds.get(row["call"]["kind"], 0) + 1
            yield row

    n = write_rows(args.out, counted())
    print(f"{name}: {n} rows -> {args.out}")
    print(f"{name}: kinds {json.dumps(dict(sorted(kinds.items())))}")
