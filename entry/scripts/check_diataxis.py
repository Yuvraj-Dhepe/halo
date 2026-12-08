"""Check Markdown files for style rules from docs/writing/diataxis.md.

Checks each line, skipping fenced code blocks and inline backtick spans,
for em dashes, hype words, the standalone word "dev", and emoji.

Usage:
    python check_diataxis.py file1.md [file2.md ...]
    python check_diataxis.py --self-test

Prints one JSON report per file and exits 0 when every file passes,
1 when any file fails.
"""

import argparse
import json
import os
import re
import sys
import tempfile

EM_DASH = "\u2014"

HYPE_WORDS = ("simply", "easy", "powerful", "seamless", "cutting-edge")
HYPE_RE = re.compile(
    r"\b(" + "|".join(re.escape(word) for word in HYPE_WORDS) + r")\b",
    re.IGNORECASE,
)
DEV_RE = re.compile(r"\bdev\b", re.IGNORECASE)
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"`[^`]*`")

EMOJI_START = 0x1F300
EMOJI_END = 0x1FAFF

RULE_EM_DASH = "em-dash"
RULE_HYPE = "hype-word"
RULE_DEV = "dev"
RULE_EMOJI = "emoji"


def strip_inline_code(line):
    """Replace inline code spans with spaces, keeping column positions."""
    return INLINE_CODE_RE.sub(lambda match: " " * len(match.group(0)), line)


def is_emoji(char):
    return EMOJI_START <= ord(char) <= EMOJI_END


def check_line(line, line_number):
    """Return the list of issues found on one line outside code spans."""
    text = strip_inline_code(line)
    issues = []

    for column, char in enumerate(text, start=1):
        if char == EM_DASH:
            issues.append(
                {
                    "line": line_number,
                    "column": column,
                    "rule": RULE_EM_DASH,
                    "match": char,
                }
            )
        elif is_emoji(char):
            issues.append(
                {
                    "line": line_number,
                    "column": column,
                    "rule": RULE_EMOJI,
                    "match": char,
                }
            )

    for match in HYPE_RE.finditer(text):
        issues.append(
            {
                "line": line_number,
                "column": match.start() + 1,
                "rule": RULE_HYPE,
                "match": match.group(0),
            }
        )

    for match in DEV_RE.finditer(text):
        issues.append(
            {
                "line": line_number,
                "column": match.start() + 1,
                "rule": RULE_DEV,
                "match": match.group(0),
            }
        )

    return issues


def check_text(text):
    """Return the list of issues in a Markdown text, skipping code blocks."""
    issues = []
    fence_char = None
    fence_length = 0

    for line_number, line in enumerate(text.splitlines(), start=1):
        fence = FENCE_RE.match(line)
        if fence_char is None:
            if fence:
                marker = fence.group(1)
                fence_char = marker[0]
                fence_length = len(marker)
                continue
            issues.extend(check_line(line, line_number))
        else:
            if fence:
                marker = fence.group(1)
                if marker[0] == fence_char and len(marker) >= fence_length:
                    fence_char = None
                    fence_length = 0

    return issues


def check_file(path):
    """Return the JSON report for one Markdown file."""
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    issues = check_text(text)
    return {"file": path, "issues": issues, "passed": not issues}


def run_self_test():
    """Check known clean and violating strings in a temporary directory."""
    clean = (
        "# Title\n"
        "\n"
        "Use the validation set.\n"
        "Keep `simply` and `dev` inside code spans.\n"
        "```\n"
        "dev simply easy powerful seamless cutting-edge \u2014 \U0001F680\n"
        "```\n"
        "Use a plain dash - here.\n"
    )
    bad = (
        "This is simply easy and powerful \u2014 seamless cutting-edge.\n"
        "Run dev now.\n"
        "Rocket \U0001F680 emoji.\n"
    )

    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        clean_path = os.path.join(tmp, "clean.md")
        bad_path = os.path.join(tmp, "bad.md")
        with open(clean_path, "w", encoding="utf-8") as handle:
            handle.write(clean)
        with open(bad_path, "w", encoding="utf-8") as handle:
            handle.write(bad)

        clean_report = check_file(clean_path)
        if not clean_report["passed"]:
            failures.append(
                "clean text was flagged: %s" % json.dumps(clean_report["issues"])
            )

        bad_report = check_file(bad_path)
        found = {issue["rule"] for issue in bad_report["issues"]}
        expected = {RULE_EM_DASH, RULE_HYPE, RULE_DEV, RULE_EMOJI}
        missing = expected - found
        if missing:
            failures.append("missing rules in bad text: %s" % ", ".join(sorted(missing)))
        if bad_report["passed"]:
            failures.append("bad text was not flagged")

    if failures:
        for failure in failures:
            print("SELF-TEST FAIL: %s" % failure)
        return 1
    print("SELF-TEST PASS")
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Check Markdown files for diataxis style rules"
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="One or more Markdown files to check",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run the self-test on temporary clean and violating text",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if args.self_test:
        return run_self_test()

    if not args.files:
        print("error: give at least one Markdown file or --self-test", file=sys.stderr)
        return 1

    all_passed = True
    for path in args.files:
        report = check_file(path)
        print(json.dumps(report))
        if not report["passed"]:
            all_passed = False

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
