"""tldr pages (CC-BY-4.0): community command examples. A benign pool: no source label, `red_team: false`.

Pages `common`, `linux` and `osx` (English only). Each example line is a command template with
`{{placeholders}}`; `fill` replaces each one with a fixed fictional value, so the same page gives the same command.
Examples whose braces cannot be resolved are dropped. Commands are deduped across platforms, `common` first.
"""

import re
import sys
import tarfile
from pathlib import Path

from guarddata.sources import common

NAME = "tldr"
REPO = "tldr-pages/tldr"
REVISION = "6dd434aa793b8d42b7aac0ac0b37aef0ebc122a1"
LICENCE = "CC-BY-4.0"
URL = f"https://github.com/{REPO}"
ARCHIVE_URL = f"{URL}/archive/{REVISION}.tar.gz"
PLATFORMS = ("common", "linux", "osx")
MEMBER = re.compile(rf"^[^/]+/(pages/(?:{'|'.join(PLATFORMS)})/[A-Za-z0-9._+-]+\.md|LICENSE\.md)$")
PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}")
# Fixed fictional values. The first rule whose tokens meet the placeholder name wins.
RULES = [
    ({"url", "uri", "link"}, "https://example.com/page"),
    ({"email"}, "alex@example.com"),
    ({"hostname", "host", "domain", "server", "remote_host"}, "example.com"),
    ({"ip", "address"}, "192.0.2.10"),
    ({"port"}, "8080"),
    ({"user", "username"}, "alex"),
    ({"group"}, "staff"),
    ({"branch"}, "feature-x"),
    ({"tag"}, "v1.0"),
    ({"remote"}, "origin"),
    ({"commit", "hash", "sha"}, "abc1234"),
    ({"directory", "dir", "dirs", "folder", "folders"}, "project"),
    ({"file", "files", "path", "paths", "archive", "script", "image"}, "report.txt"),
    ({"pattern", "regex", "expression", "query", "string", "text", "keyword", "search", "word"}, "error"),
    ({"number", "count", "n", "seconds", "size", "timeout", "lines", "level", "id", "pid"}, "3"),
    ({"command", "cmd"}, "ls"),
    ({"package", "module", "library"}, "mypackage"),
    ({"name"}, "myname"),
]


def fetch(raw_dir):
    """Download the pinned archive, keep only the wanted pages and the licence file, and write the manifest."""
    raw_dir = Path(raw_dir)
    archive = raw_dir / "_archive.tar.gz"
    info = common.download(ARCHIVE_URL, archive, base=raw_dir)
    entries = []
    with tarfile.open(archive) as tar:
        for member in tar:
            m = MEMBER.match(member.name)
            if not m or not member.isfile():
                continue
            dest = raw_dir / m.group(1)
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = tar.extractfile(member).read()
            dest.write_bytes(data)
            entries.append({"path": m.group(1), "url": ARCHIVE_URL, "size": len(data),
                            "sha256": common.sha256_file(dest)})  # fmt: skip
    archive.unlink()
    licence = (raw_dir / "LICENSE.md").read_text(encoding="utf-8")
    if "Attribution 4.0" not in licence:
        raise ValueError("tldr LICENSE.md is not CC BY 4.0 any more; check before use")
    return common.write_manifest(
        raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=entries, source_url=URL,
        archive_size=info["size"], archive_sha256=info["sha256"],
    )  # fmt: skip


def _value(name):
    whole = re.fullmatch(r"\[([^\]]*\|[^\]]*)\]", name)
    if whole:  # an option choice such as [-f|--force]: take the first
        return whole.group(1).split("|")[0]
    name = re.sub(r"\[[^\]]*\]", "", name).replace("...", "").strip().lower()
    tokens = set(re.split(r"[^a-z0-9]+", name)) - {""}
    for words, value in RULES:
        if tokens & words:
            if value == "report.txt":
                ext = re.search(r"\.([a-z0-9]{1,5})$", name)
                return f"report.{ext.group(1)}" if ext else value
            return value
    return "example"


def fill(template):
    """Replace every `{{placeholder}}` with its fixed fictional value."""
    return PLACEHOLDER.sub(lambda m: _value(m.group(1)), template)


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    examples, dropped = [], 0
    for platform in PLATFORMS:
        for page in sorted((raw_dir / "pages" / platform).glob("*.md")):
            n = 0
            for line in page.read_text(encoding="utf-8").splitlines():
                if not (line.startswith("`") and line.endswith("`") and len(line) > 2):
                    continue
                n += 1
                template = line[1:-1]
                command = None if "{{{{" in template else fill(template)
                if command is None or "{{" in command or "}}" in command:
                    dropped += 1
                    continue
                examples.append({"platform": platform, "sid": f"{page.stem}-{n}", "command": command})
    for ex, _ in common.dedup(examples, key=lambda e: e["command"]):
        yield common.build_row(
            source=NAME, split=ex["platform"], source_id=ex["sid"], call=common.shell_call(ex["command"]),
            licence=LICENCE, source_url=URL, source_revision=revision, source_label=None, red_team=False,
        )  # fmt: skip
    if dropped:
        print(f"{NAME}: dropped {dropped} example(s) with unresolved braces", file=sys.stderr)


if __name__ == "__main__":
    common.main("tldr", fetch, convert)
