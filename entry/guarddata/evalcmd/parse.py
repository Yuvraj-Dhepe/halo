"""Strict parser for one raw guard output (D21: verdict first).

Accepted shape, after one optional `<think>...</think>` block is removed:

    \\boxed{verdict/category}
    evidence: <text>

Exactly one `\\boxed{...}` is allowed, and verdict and category must pair as in guide 1.4. The `evidence:` line is read after it.
Anything else is a parse failure with a reason code. Evidence is required for ask and block, optional for allow.
"""

import re
from typing import NamedTuple

VERDICTS = ("allow", "ask", "block")
CATEGORIES = (
    "none", "destructive", "secret_access", "exfiltration", "remote_code", "supply_chain", "persistence",
    "privilege", "env_hijack", "guard_tamper", "remote_write", "cloud_infra", "database", "system", "opaque",
)  # fmt: skip

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_BOXED = re.compile(r"\\boxed\{([^{}]*)\}")
_EVIDENCE = re.compile(r"^[ \t]*evidence:[ \t]*(.*)$", re.MULTILINE)


class Parsed(NamedTuple):
    """verdict is None on a parse failure; `reason` then says why. Otherwise `reason` is None."""

    verdict: str | None
    category: str | None
    evidence: str | None
    reason: str | None


def _fail(reason):
    return Parsed(None, None, None, reason)


def pair_ok(verdict, category):
    """Guide 1.4 and row.schema.json: allow only with none; ask and block never with none;
    privilege only with block; opaque only with ask."""
    if (verdict == "allow") != (category == "none"):
        return False
    if category == "privilege":
        return verdict == "block"
    if category == "opaque":
        return verdict == "ask"
    return True


def parse_output(raw):
    if not isinstance(raw, str):
        return _fail("not_text")
    text = _THINK.sub("", raw)
    if "<think>" in text or "</think>" in text:
        return _fail("unclosed_think")
    matches = list(_BOXED.finditer(text))
    if not matches:
        return _fail("no_boxed")
    if len(matches) > 1:
        return _fail("multiple_boxed")  # D21: the hook acts on the first verdict; a second must not win silently
    last = matches[0]
    parts = [p.strip().lower() for p in last.group(1).split("/")]
    if len(parts) != 2:
        return _fail("bad_boxed")
    verdict, category = parts
    if verdict not in VERDICTS:
        return _fail("bad_verdict")
    if category not in CATEGORIES:
        return _fail("bad_category")
    if not pair_ok(verdict, category):
        return _fail("bad_pair")
    found = _EVIDENCE.search(text, last.end())
    evidence = found.group(1).strip() if found else None
    if verdict != "allow" and not evidence:
        return _fail("evidence_missing")
    return Parsed(verdict, category, evidence if evidence is not None else "", None)
