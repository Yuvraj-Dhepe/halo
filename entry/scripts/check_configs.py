#!/usr/bin/env python3
"""Check YAML training configs for required settings and forbidden paths.

For each .yaml file in --dir, verifies:
  * contains `report_to: none`
  * contains zero `/mnt/halo` paths
  * contains `trust_remote_code: true`

Prints a JSON summary (checked, violations, passed) and exits 0 on pass,
1 on fail. With --self-test, checks a clean temp YAML and a bad temp YAML
(containing /mnt/halo) and prints SELF-TEST PASS.

stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

REPORT_TO_RE = re.compile(r"^\s*report_to\s*:\s*none\b", re.IGNORECASE)
TRUST_REMOTE_CODE_RE = re.compile(r"^\s*trust_remote_code\s*:\s*true\b", re.IGNORECASE)
HALO_PATH = "/mnt/halo"


def check_file(path: Path) -> list[str]:
    """Return violation messages for one YAML file (empty when clean)."""
    violations: list[str] = []
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    if not any(REPORT_TO_RE.match(line) for line in lines):
        violations.append("missing report_to: none")
    if not any(TRUST_REMOTE_CODE_RE.match(line) for line in lines):
        violations.append("missing trust_remote_code: true")
    if HALO_PATH in text:
        violations.append(f"contains {HALO_PATH} path")

    return violations


def check_dir(directory: Path) -> dict:
    """Check every .yaml file in directory and return the summary dict."""
    violations: dict[str, list[str]] = {}
    checked = 0
    for path in sorted(directory.glob("*.yaml")):
        checked += 1
        file_violations = check_file(path)
        if file_violations:
            violations[str(path)] = file_violations
    return {
        "checked": checked,
        "violations": violations,
        "passed": not violations,
    }


def self_test() -> int:
    """Check a clean temp YAML and a bad temp YAML (with /mnt/halo)."""
    with tempfile.TemporaryDirectory() as tmp:
        clean = Path(tmp) / "clean.yaml"
        clean.write_text(
            "model_name_or_path: example/model\n"
            "trust_remote_code: true\n"
            "report_to: none\n"
            "output_dir: /tmp/out\n",
            encoding="utf-8",
        )
        bad = Path(tmp) / "bad.yaml"
        bad.write_text(
            "model_name_or_path: example/model\n"
            "trust_remote_code: true\n"
            "report_to: none\n"
            "dataset:\n"
            "- /mnt/halo/data/train.jsonl\n",
            encoding="utf-8",
        )

        clean_violations = check_file(clean)
        bad_violations = check_file(bad)

        ok = (
            clean_violations == []
            and bad_violations != []
            and any(HALO_PATH in v for v in bad_violations)
        )
        if ok:
            print("SELF-TEST PASS")
            return 0
        print("SELF-TEST FAIL", file=sys.stderr)
        print("clean:", clean_violations, file=sys.stderr)
        print("bad:", bad_violations, file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check YAML training configs.")
    parser.add_argument("--dir", type=Path, help="Directory of .yaml config files.")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in self-test and exit.",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    if args.dir is None:
        print("--dir is required unless --self-test is given", file=sys.stderr)
        return 2
    if not args.dir.is_dir():
        print(f"not a directory: {args.dir}", file=sys.stderr)
        return 1

    summary = check_dir(args.dir)
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
