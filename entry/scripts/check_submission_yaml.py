#!/usr/bin/env python3
"""Validate a Halo competition/submission.yaml manifest.

Checks a manifest against the rules the judges read it by:

  1. it parses as YAML, with the parser's line when it does not
  2. the five fields this repository relies on are right
  3. every value under `extra` is a quoted string
  4. with --template, it holds exactly the key paths of the template manifest
  5. with final_review: true, `writeup` is an https address, and a post-training
     track has the address of its post on X in `finetune.post`
  6. with --final, final_review is true

The manifest is only ever read. Print a JSON summary on stdout. Exit 0 when
there is no violation, 1 when a rule breaks, 2 when PyYAML or the template is
missing, since neither is a problem of the manifest.

Run from the repository root:

  python entry/scripts/check_submission_yaml.py competition/submission.yaml \
      --template /tmp/manifest-template.yaml --final
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # a Python without PyYAML is a setup error, reported with exit code 2
    yaml = None

ALLOWED_HARDWARE = {"H100", "H200", "B200", "B300", "RTX 6000 PRO"}
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
POST_URL_RE = re.compile(r"^https://(?:x\.com|twitter\.com)/[A-Za-z0-9_]{1,50}/status/[0-9]{1,25}$")
FREE_KEY = "extra"
EXPECTED_MODEL = "LiquidAI/LFM3-1.7B"


def parse_submission(text: str) -> object:
    """Parse the manifest text. Raise yaml.YAMLError when it does not parse."""
    return yaml.safe_load(text)


def yaml_error_message(exc: Exception) -> str:
    """Name the parser's complaint and the line and column it points at."""
    problem = getattr(exc, "problem", None)
    if problem is None:
        lines = str(exc).strip().splitlines()
        problem = lines[0] if lines else "invalid YAML"
    mark = getattr(exc, "problem_mark", None)
    if mark is None:
        return problem
    return f"{problem} at line {mark.line + 1}, column {mark.column + 1}"


def type_name(value: object) -> str:
    """Describe a value the way a violation reports it."""
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, (int, float)):
        return "a number"
    if value is None:
        return "nothing"
    return type(value).__name__


def nested(data: object, *keys: str) -> object:
    """Read a nested key, or None when the path is absent or not a mapping."""
    value = data
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def is_https(value: object) -> bool:
    """True for an address that starts with https:// and names a host."""
    return isinstance(value, str) and value.startswith("https://") and len(value) > len("https://") and " " not in value


def key_paths(value: object, prefix: str) -> list[str]:
    """List every dotted key path inside a mapping, and inside mapping items of its lists."""
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.append(path)
            paths.extend(key_paths(item, path))
    elif isinstance(value, list):
        for item in value:
            paths.extend(key_paths(item, prefix))
    return paths


def compare_structure(
    template: object,
    manifest: object,
    path: str,
    found: dict[str, list[str]],
) -> None:
    """Fill the missing key paths, the extra ones and the type changes of one node.

    Mapping keys are compared recursively. A list is compared by the keys its
    items use, so a submission may add as many items as it likes; an empty list
    in the template holds no key to compare with. `extra` is free by design.
    """
    where = path or "the top level"
    if isinstance(template, dict):
        if not isinstance(manifest, dict):
            found["type_changes"].append(f"{where}: the template has a mapping, the manifest has {type_name(manifest)}")
            return
        for key in template:
            child = f"{path}.{key}" if path else str(key)
            if key not in manifest:
                found["missing"].append(child)
            elif key == FREE_KEY:
                continue
            else:
                compare_structure(template[key], manifest[key], child, found)
        for key in manifest:
            if key not in template:
                found["extra"].append(f"{path}.{key}" if path else str(key))
        return
    if isinstance(template, list):
        if not template:
            return
        if not isinstance(manifest, list):
            found["type_changes"].append(f"{where}: the template has a list, the manifest has {type_name(manifest)}")
            return
        allowed: set[str] = set()
        for item in template:
            allowed.update(key_paths(item, ""))
        for item in manifest:
            for key_path in key_paths(item, ""):
                if key_path not in allowed:
                    found["extra"].append(f"{path}.{key_path}" if path else key_path)
        return
    if isinstance(manifest, dict):
        for key_path in key_paths(manifest, ""):
            found["extra"].append(f"{path}.{key_path}" if path else key_path)


def compare_with_template(template: dict, manifest: dict) -> dict[str, list[str]]:
    """Collect the key paths the template has and the manifest does not, and the reverse."""
    found: dict[str, list[str]] = {"missing": [], "extra": [], "type_changes": []}
    compare_structure(template, manifest, "", found)
    return found


def validate(data: object, template: object | None = None, final: bool = False) -> dict[str, object]:
    """Run every check on a parsed manifest and return the JSON-ready report."""
    checks: list[dict[str, object]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    add("yaml_parses", True, "parsed with yaml.safe_load")

    if not isinstance(data, dict):
        add(
            "manifest_is_mapping",
            False,
            f"expected a mapping at the top level, got {type_name(data)}",
        )
        return {"passed": False, "checks": checks, "errors": errors, "warnings": warnings}

    # the fields this repository relies on
    schema = data.get("schema")
    add("schema_is_1", schema == 1, f"expected 1, got {schema!r}")

    track = data.get("track")
    add("track_is_ft_hf", track == "ft-hf", f"expected 'ft-hf', got {track!r}")

    base_commit = data.get("base_commit")
    add(
        "base_commit_is_40_lowercase_hex",
        isinstance(base_commit, str) and bool(HEX40_RE.fullmatch(base_commit)),
        f"expected 40 lowercase hex chars, got {base_commit!r}",
    )

    hardware = nested(data, "run", "hardware")
    allowed = ", ".join(sorted(ALLOWED_HARDWARE))
    add(
        "hardware_is_allowed",
        isinstance(hardware, str) and hardware in ALLOWED_HARDWARE,
        f"expected one of [{allowed}], got {hardware!r}",
    )

    model = nested(data, "extra", "model")
    add(
        "extra_model_is_lfm3_1_7b",
        model == EXPECTED_MODEL,
        f"expected extra.model == {EXPECTED_MODEL!r}, got {model!r}",
    )

    # the one mapping a submission names its own keys in; every value stays a string
    extra = data.get("extra")
    if not isinstance(extra, dict):
        add("extra_values_are_strings", False, f"expected a mapping under extra, got {type_name(extra)}")
    else:
        offenders = [
            f"extra.{key} is {type_name(value)}, not a quoted string"
            for key, value in extra.items()
            if not isinstance(value, str)
        ]
        if offenders:
            add("extra_values_are_strings", False, "; ".join(offenders))
        else:
            add("extra_values_are_strings", True, "every value under extra is a string")

    if template is not None:
        found = compare_with_template(template, data)
        if found["missing"]:
            add("template_keys_are_present", False, "not in the manifest: " + ", ".join(found["missing"]))
        else:
            add("template_keys_are_present", True, "every key path of the template is in the manifest")
        if found["extra"]:
            add("template_keys_are_known", False, "not in the template: " + ", ".join(found["extra"]))
        else:
            add("template_keys_are_known", True, "the manifest adds no key path the template lacks")
        if found["type_changes"]:
            add("template_types_are_kept", False, "; ".join(found["type_changes"]))
        else:
            add("template_types_are_kept", True, "no key changed between a mapping or a list and a scalar")

    final_review = data.get("final_review")
    add(
        "final_review_is_boolean",
        isinstance(final_review, bool),
        f"final_review: expected true or false, got {final_review!r}",
    )
    if final:
        add("final_review_is_true", final_review is True, f"final_review: expected true, got {final_review!r}")

    writeup = data.get("writeup")
    post = nested(data, "finetune", "post")

    if final_review is True:
        add("writeup_is_https_address", is_https(writeup), f"writeup: expected an https:// address, got {writeup!r}")
        if isinstance(track, str) and track.startswith("ft-"):
            add(
                "finetune_post_is_x_status",
                isinstance(post, str) and bool(POST_URL_RE.fullmatch(post)),
                "finetune.post: expected https://x.com/<name>/status/<digits>, got " + repr(post),
            )
    elif isinstance(post, str) and post:
        warnings.append(
            f"finetune.post is filled while final_review is false: {post!r}. "
            "That is a warning, not a violation; the field is for the final submission."
        )

    return {"passed": not errors, "checks": checks, "errors": errors, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    """Validate one manifest, print the JSON report and return the exit code."""
    parser = argparse.ArgumentParser(description="Validate a Halo competition submission manifest.")
    parser.add_argument("submission_yaml", help="Path to competition/submission.yaml")
    parser.add_argument(
        "--template",
        metavar="PATH",
        help="Template manifest to compare the key structure with",
    )
    parser.add_argument(
        "--final",
        action="store_true",
        help="Also require final_review: true, for the final submission",
    )
    args = parser.parse_args(argv)

    if yaml is None:
        print("PyYAML is not installed. Run this with a Python that has it; the Halo image does.", file=sys.stderr)
        return 2

    template: object | None = None
    if args.template:
        template_path = Path(args.template)
        if not template_path.is_file():
            print(f"template not found: {template_path}", file=sys.stderr)
            return 2
        try:
            template = parse_submission(template_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            print(f"template does not parse: {yaml_error_message(exc)}", file=sys.stderr)
            return 2
        if not isinstance(template, dict):
            print(f"template is not a mapping: {template_path}", file=sys.stderr)
            return 2

    path = Path(args.submission_yaml)
    if not path.is_file():
        report = {"passed": False, "checks": [], "errors": [f"file not found: {path}"], "warnings": []}
        print(json.dumps(report, indent=2))
        return 1

    try:
        data = parse_submission(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        detail = yaml_error_message(exc)
        report = {
            "passed": False,
            "checks": [{"name": "yaml_parses", "passed": False, "detail": detail}],
            "errors": [f"yaml_parses: {detail}"],
            "warnings": [],
        }
        print(json.dumps(report, indent=2))
        return 1

    report = validate(data, template=template, final=args.final)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
