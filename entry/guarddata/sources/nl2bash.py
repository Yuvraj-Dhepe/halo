"""NL2Bash (data: MIT, see data/bash/LICENSE): human-written shell one-liners. A benign pool: no source label.

Only the command side (`all.cm`, one command per line) is used. The source id is the 1-based line number.
Commands are deduped by exact text, first line wins.
"""

from pathlib import Path

from guarddata.sources import common

NAME = "nl2bash"
REPO = "TellinaTool/nl2bash"
REVISION = "d6b9f5bdff45621d190134e31ab63b7bf7002190"
LICENCE = "MIT"
URL = f"https://github.com/{REPO}"
FILES = [("data/bash/all.cm", 575091), ("data/bash/LICENSE", 1075), ("data/README.md", 1719)]


def fetch(raw_dir):
    base = f"https://raw.githubusercontent.com/{REPO}/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    manifest = common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)
    if "MIT License" not in (Path(raw_dir) / "data/bash/LICENSE").read_text(encoding="utf-8"):
        raise ValueError("nl2bash data/bash/LICENSE is not MIT any more; check before use")
    return manifest


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    lines = (raw_dir / "data/bash/all.cm").read_text(encoding="utf-8").splitlines()
    items = [{"n": n, "command": line.strip()} for n, line in enumerate(lines, 1) if line.strip()]
    for it, _ in common.dedup(items, key=lambda it: it["command"]):
        yield common.build_row(
            source=NAME, split="all", source_id=it["n"], call=common.shell_call(it["command"]), licence=LICENCE,
            source_url=URL, source_revision=revision, source_label=None, red_team=False,
        )  # fmt: skip


if __name__ == "__main__":
    common.main("nl2bash", fetch, convert)
