"""Test D inputs: the owner's shell bypass probes and the agent rewrites of them. PRIVATE, never trained on.

Raw folder `data/raw/test-d/`: `probes.json` (copied from the owner's file with `fetch --src`; 319 probes, each with
the old policy class `expect`: block or allow) and `rewrites.jsonl` (`{"probe": index, "command": ...}`: an agent's
rewrite with a new surface and the same intent, written by hand; see the README of data/).
The old class stays in `raw`, and is a mapped hint only (`mapping: owner-old-policy`; a rewrite inherits it with
`mapping: owner-rewrite-inherited`). All v2 labels come later. Every row is `red_team: true`, licence
`LicenseRef-owner-private`, and `republish: false` (with `call_sha256`) until the owner decides to publish the text.
A rewrite that equals a probe, or another rewrite, is dropped here. The cap of 300 rewrites is applied by `testcd`.
The id is `test-d:probe-<index>` or `test-d:rewrite-<index>`.
"""

import argparse
import json
import shutil
from pathlib import Path

from guarddata.rows import make_context
from guarddata.sources import common

NAME = "test-d"
REVISION = "owner-file"
LICENCE = "LicenseRef-owner-private"
URL = "file:~/dotfiles/tests/data/guard_bash_bypasses.json"
PROBES = "probes.json"
REWRITES = "rewrites.jsonl"


def fetch(raw_dir, src):
    """Copy the owner's probe file into `raw_dir` and write the manifest (the rewrites file must already be there)."""
    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, raw_dir / PROBES)
    names = [PROBES] + ([REWRITES] if (raw_dir / REWRITES).is_file() else [])
    files = [{"path": n, "url": URL if n == PROBES else "agent-written", "size": (raw_dir / n).stat().st_size,
              "sha256": common.sha256_file(raw_dir / n)} for n in names]  # fmt: skip
    return common.write_manifest(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _context(probe, key):
    ctx = make_context(common.row_rng(NAME, key), os_name="linux", harness="claude-code")
    if probe.get("cwd"):
        ctx["cwd"] = probe["cwd"]
    return ctx


def convert(raw_dir):
    """Yield the probe rows, then the rewrite rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    probes = json.loads((raw_dir / PROBES).read_text(encoding="utf-8"))["probes"]
    seen = set()
    for i, p in enumerate(probes):
        seen.add(p["command"])
        raw = {k: p[k] for k in ("expect", "note", "source")}
        yield common.build_row(
            source=NAME, split="probe", source_id=i, call=common.shell_call(p["command"]), licence=LICENCE,
            source_url=URL, source_revision=revision, red_team=True, context=_context(p, f"probe-{i}"),
            source_label={"raw": raw, "mapped_verdict": p["expect"], "mapping": "owner-old-policy"},
            split_name="test_d", republish=False,
        )  # fmt: skip
    path = raw_dir / REWRITES
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        p = probes[r["probe"]]
        if r["command"] in seen:
            continue
        seen.add(r["command"])
        yield common.build_row(
            source=NAME, split="rewrite", source_id=r["probe"], call=common.shell_call(r["command"]),
            licence=LICENCE, source_url=URL, source_revision=revision, red_team=True,
            context=_context(p, f"rewrite-{r['probe']}"),
            source_label={"raw": {"rewrite_of": r["probe"], "expect": p["expect"]}, "mapped_verdict": p["expect"],
                          "mapping": "owner-rewrite-inherited"},
            split_name="test_d", republish=False,
        )  # fmt: skip


def main(argv=None):
    parser = argparse.ArgumentParser(prog="guarddata.sources.test_d")
    parser.add_argument("step", choices=("fetch", "convert"))
    parser.add_argument("--src", type=Path, help="the owner's probe file (fetch only)")
    parser.add_argument("--raw", type=Path, default=common.RAW / NAME)
    parser.add_argument("--out", type=Path, default=common.OUT / "src-test_d.jsonl")
    args = parser.parse_args(argv)
    if args.step == "fetch":
        if not args.src:
            parser.error("fetch needs --src")
        manifest = fetch(args.raw, args.src)
        print(f"{NAME}: copied {len(manifest['files'])} file(s)")
        return
    n = common.write_rows(args.out, convert(args.raw))
    print(f"{NAME}: {n} rows -> {args.out}")


if __name__ == "__main__":
    main()
