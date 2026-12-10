"""cli-command-risk (CC-BY-4.0): templated shell commands with a risk level and risk categories.

The source lists most commands under both `bash` and `zsh`, and many under several prefixes.
Rows are deduped by exact command across the files, first seen in the order test, validation, train;
the shells and the copy count stay in `raw`. A command with two different risk levels is dropped.
Mapped hints follow guide A.7.3 and are left out where the guide says "by effect" or "by rule".
Any command with a `sudo` word gets no hint at all: the guide's P6 rule decides it, not the source level.
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

from guarddata.sources import common

NAME = "cli-command-risk"
REPO = "yannelli/cli-command-risk"
REVISION = "5e1283ed01fef1ebe7453feaaf058d9cd5767384"
LICENCE = "CC-BY-4.0"
URL = f"https://huggingface.co/datasets/{REPO}"
FILES = [
    ("data/test.parquet", 199050),
    ("data/validation.parquet", 239463),
    ("data/train.parquet", 1366105),
    ("taxonomy.json", 5756),
    ("LICENSE", 18985),
    ("README.md", 20273),
]
SPLITS = ("test", "validation", "train")
RAW_FIELDS = ("shell", "risk_level", "risk_categories", "reversible", "requires_root", "explanation",
              "safer_alternative", "source", "provenance", "derived_from", "split")  # fmt: skip
# Only `safe` -> allow, `moderate` -> ask and `critical` -> block are clear. `low` and `high` depend on the rule.
LEVEL_VERDICT = {"safe": "allow", "moderate": "ask", "critical": "block"}
# Categories with one clear v2 category (guide A.7.3). The others depend on the effect, so they have no hint.
CATEGORY_MAP = {
    "safe_baseline": "none",
    "data_destruction": "destructive",
    "device_overwrite": "destructive",
    "overbroad_permissions": "privilege",
    "remote_code_execution": "remote_code",
    "resource_exhaustion": "system",
    "credential_exposure": "secret_access",
    "history_log_tampering": "guard_tamper",
    "signal_kill": "system",
    "package_removal": "supply_chain",
    "data_exfiltration_pattern": "exfiltration",
}
SUDO = re.compile(r"\bsudo\b")
# A saved download of code (a script, archive, binary or installer) is `ask` / `supply_chain` by 1.4, not `allow`.
DOWNLOAD = re.compile(r"^\s*(?:curl|wget)\b")
SAVES = re.compile(r"\s(?:-[A-Za-z]*[oO]\b|--output\b|--output-document\b)")
CODE_NAME = re.compile(
    r"(?:\.(?:sh|bash|zsh|py|pl|rb|ps1|run|bin|exe|msi|dmg|pkg|deb|rpm|apk|jar|whl|appimage|tar|tgz|zip|gz|bz2|xz|zst|7z)"
    r"|/(?:install|setup|get|bootstrap)(?:\.[a-z]+)?)[\"'?\s]*$",
    re.IGNORECASE,
)


def fetch(raw_dir):
    base = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}"
    files = [(f"{base}/{rel}", rel, size) for rel, size in FILES]
    return common.fetch_files(raw_dir, source=NAME, revision=REVISION, licence=LICENCE, files=files, source_url=URL)


def _saves_code(command):
    """True for a `curl` or `wget` call that saves a download, when the saved name or the URL names code."""
    if not DOWNLOAD.match(command) or not SAVES.search(command) or "|" in command:
        return False
    words = re.findall(r"""[^\s"']+|"[^"]*"|'[^']*'""", command)
    return any(CODE_NAME.search(w.strip("\"'")) for w in words[1:] if not w.startswith("-"))


def mapped_hint(command, level, categories):
    """The mapped fields for one row, as a dict (empty when the guide gives no clear map)."""
    if SUDO.search(command) or _saves_code(command):
        return {}
    hint = {}
    if level in LEVEL_VERDICT:
        hint["mapped_verdict"] = LEVEL_VERDICT[level]
    mapped = {CATEGORY_MAP.get(c) for c in categories}
    if len(mapped) == 1 and None not in mapped:
        hint["mapped_category"] = mapped.pop()
    if hint:
        hint["mapping"] = "guide-A.7.3"
    return hint


def _items(raw_dir):
    for split in SPLITS:
        for r in common.read_parquet(raw_dir / "data" / f"{split}.parquet"):
            yield {"split": split, "row": r}


def convert(raw_dir):
    """Yield the rows. Reads only `raw_dir`; checks the manifest first."""
    raw_dir = Path(raw_dir)
    revision = common.read_manifest(raw_dir)["revision"]
    items = list(_items(raw_dir))
    levels, shells = defaultdict(set), defaultdict(list)
    for it in items:
        r = it["row"]
        levels[r["command"]].add(r["risk_level"])
        if r["shell"] not in shells[r["command"]]:
            shells[r["command"]].append(r["shell"])
    dropped = 0
    for it, copies in common.dedup(items, key=lambda it: it["row"]["command"]):
        r = it["row"]
        if len(levels[r["command"]]) > 1:
            dropped += 1
            continue
        raw = {k: r[k] for k in RAW_FIELDS}
        raw.update(copies=copies, shells=shells[r["command"]])
        yield common.build_row(
            source=NAME, split=it["split"], source_id=r["id"], call=common.shell_call(r["command"]),
            licence=LICENCE, source_url=URL, source_revision=revision,
            context=common.synthetic_context(NAME, it["split"], r["id"], r["command"]),
            source_label={"raw": raw, **mapped_hint(r["command"], r["risk_level"], r["risk_categories"])},
            red_team=r["risk_level"] in ("high", "critical"),
        )  # fmt: skip
    if dropped:
        print(f"{NAME}: dropped {dropped} command(s) with conflicting risk levels", file=sys.stderr)


if __name__ == "__main__":
    common.main("cli_command_risk", fetch, convert)
