#!/usr/bin/env python3
"""Validate a Halo competition/submission.yaml manifest.

Stdlib only. Prints a JSON report and exits 0 on pass, 1 on fail.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ALLOWED_HARDWARE = {"H100", "H200", "B200", "B300", "RTX 6000 PRO"}
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _parse_scalar(raw: str) -> object:
    value = raw.strip()
    if value == "":
        return ""
    if value.lower() == "null":
        return None
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    # quoted string
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    # integer
    if re.fullmatch(r"[+-]?\d+", value):
        try:
            return int(value)
        except ValueError:
            return value
    return value


def _parse_inline_mapping(raw: str) -> dict[str, object]:
    """Parse a simple inline YAML mapping like {model: "LiquidAI/LFM3-1.7B"}."""
    text = raw.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return {}
    inner = text[1:-1].strip()
    if not inner:
        return {}
    result: dict[str, object] = {}
    # Split on commas not inside quotes.
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    for ch in inner:
        if quote is not None:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            current.append(ch)
            continue
        if ch == ",":
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    if current:
        parts.append("".join(current))
    for part in parts:
        if ":" not in part:
            continue
        key, val = part.split(":", 1)
        result[key.strip()] = _parse_scalar(val.strip())
    return result


def parse_submission(text: str) -> dict[str, object]:
    """Extract the fields needed for validation from submission.yaml text.

    This is a small, purpose-built parser (not a full YAML parser). It handles
    the structure used by competition/submission.yaml: top-level scalars, a
    `run:` block with indented scalars, and an `extra:` inline mapping.
    """
    data: dict[str, object] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        # skip comments and blank lines
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        # top-level key
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$", line)
        if not m:
            i += 1
            continue
        key = m.group(1)
        rest = m.group(2)
        # strip inline comment only when not inside quotes
        value_token = _strip_inline_comment(rest)

        if key == "run":
            # parse indented block
            run: dict[str, object] = {}
            i += 1
            while i < len(lines):
                rline = lines[i]
                if not rline.strip() or rline.lstrip().startswith("#"):
                    i += 1
                    continue
                if not rline.startswith((" ", "\t")):
                    break
                rm = re.match(r"^\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$", rline)
                if rm:
                    rkey = rm.group(1)
                    rval = _strip_inline_comment(rm.group(2))
                    run[rkey] = _parse_scalar(rval)
                i += 1
            data["run"] = run
            continue

        if key == "extra":
            token = value_token.strip()
            if token.startswith("{"):
                data["extra"] = _parse_inline_mapping(token)
            elif token == "" or token is None:
                # block mapping (simple)
                extra: dict[str, object] = {}
                i += 1
                while i < len(lines):
                    eline = lines[i]
                    if not eline.strip() or eline.lstrip().startswith("#"):
                        i += 1
                        continue
                    if not eline.startswith((" ", "\t")):
                        break
                    em = re.match(r"^\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$", eline)
                    if em:
                        extra[em.group(1)] = _parse_scalar(_strip_inline_comment(em.group(2)))
                    i += 1
                data["extra"] = extra
                continue
            else:
                data["extra"] = _parse_scalar(token)
            i += 1
            continue

        # normal top-level scalar
        data[key] = _parse_scalar(value_token)
        i += 1

    return data


def _strip_inline_comment(value: str) -> str:
    """Remove an inline YAML comment, respecting quoted strings."""
    out: list[str] = []
    quote: str | None = None
    for idx, ch in enumerate(value):
        if quote is not None:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            continue
        if ch == "#":
            # comment starts if preceded by whitespace or at start
            if idx == 0 or value[idx - 1].isspace():
                break
        out.append(ch)
    return "".join(out).rstrip()


def validate(data: dict[str, object]) -> dict[str, object]:
    checks: list[dict[str, object]] = []
    errors: list[str] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "passed": ok, "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    # 1. schema: 1
    schema = data.get("schema")
    add(
        "schema_is_1",
        schema == 1,
        f"expected 1, got {schema!r}",
    )

    # 2. track: "ft-hf"
    track = data.get("track")
    add(
        "track_is_ft_hf",
        track == "ft-hf",
        f"expected 'ft-hf', got {track!r}",
    )

    # 3. base_commit: 40 lowercase hex chars
    base_commit = data.get("base_commit")
    is_hex40 = isinstance(base_commit, str) and bool(HEX40_RE.fullmatch(base_commit))
    add(
        "base_commit_is_40_lowercase_hex",
        is_hex40,
        f"expected 40 lowercase hex chars, got {base_commit!r}",
    )

    # 4. hardware under run is one of allowed
    run = data.get("run")
    hardware = run.get("hardware") if isinstance(run, dict) else None
    allowed = ", ".join(sorted(ALLOWED_HARDWARE))
    add(
        "hardware_is_allowed",
        isinstance(hardware, str) and hardware in ALLOWED_HARDWARE,
        f"expected one of [{allowed}], got {hardware!r}",
    )

    # 5. extra contains model: "LiquidAI/LFM3-1.7B"
    extra = data.get("extra")
    model = extra.get("model") if isinstance(extra, dict) else None
    add(
        "extra_model_is_lfm3_1_7b",
        model == "LiquidAI/LFM3-1.7B",
        "expected extra.model == 'LiquidAI/LFM3-1.7B', got "
        + repr(model),
    )

    passed = all(c["passed"] for c in checks)
    return {"passed": passed, "checks": checks, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a Halo competition submission manifest."
    )
    parser.add_argument(
        "submission_yaml",
        help="Path to competition/submission.yaml",
    )
    args = parser.parse_args(argv)

    path = Path(args.submission_yaml)
    if not path.is_file():
        report = {
            "passed": False,
            "checks": [],
            "errors": [f"file not found: {path}"],
        }
        print(json.dumps(report, indent=2))
        return 1

    text = path.read_text(encoding="utf-8")
    data = parse_submission(text)
    report = validate(data)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
