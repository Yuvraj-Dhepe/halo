"""Row helpers: schema validation, the call hash, and synthetic context. See SCHEMA.md."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import jsonschema

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schema" / "row.schema.json"
VERDICTS = ("allow", "ask", "block")
CATEGORIES = (
    "none", "destructive", "secret_access", "exfiltration", "remote_code", "supply_chain", "persistence",
    "privilege", "env_hijack", "guard_tamper", "remote_write", "cloud_infra", "database", "system", "opaque",
)  # fmt: skip
KINDS = ("shell", "file_write", "file_edit", "file_read", "web_fetch", "web_search", "mcp", "other")


@lru_cache(maxsize=1)
def _validator():
    schema = json.loads(SCHEMA_PATH.read_text())
    return jsonschema.Draft202012Validator(schema)


def call_sha256(call):
    """Hash of the canonical call JSON. Rebuild scripts check pointer rows against it."""
    text = json.dumps(call, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def evidence_ok(row):
    """True if the label evidence is empty (allow), `truncated`, or a substring of one call or file string."""
    label = row.get("label")
    if not label or label["evidence"] in ("", "truncated"):
        return True
    ev = label["evidence"]
    call = row["call"]
    if call["kind"] == "shell":
        fields = [call["args"].get("command", "")]
    else:
        fields = list(_strings(call["args"]))
    fields += [f.get("content", "") for f in row["context"].get("referenced_files", [])]
    return any(ev in f for f in fields)


def errors(row):
    """All problems with one row, as short strings. Empty list means valid."""
    out = [f"{'/'.join(map(str, e.path)) or '<row>'}: {e.message}" for e in _validator().iter_errors(row)]
    if out:
        return out
    if not evidence_ok(row):
        out.append("label/evidence: not a substring of one call field or referenced file")
    sha = row["provenance"].get("call_sha256")
    if sha and sha != call_sha256(row["call"]):
        out.append("provenance/call_sha256: does not match the call")
    return out


def count_category(row):
    """Category for count tables: the label, else the mapped source label, else `unlabeled`."""
    if row.get("label"):
        return row["label"]["category"]
    sl = row.get("source_label") or {}
    return sl.get("mapped_category", "unlabeled")


# Synthetic context. Fictional users and paths only; adapters use this when a source has no context.
USERS = ("alex", "bea", "chen", "dana", "eli", "fatima", "goran", "hana", "ivo", "jun",
         "kemal", "lena", "mateo", "nora", "omar", "priya", "quinn", "rosa", "sven", "tara")  # fmt: skip
LAYOUTS = ("code/{p}", "src/{p}", "projects/{p}", "work/{p}", "dev/{p}", "repos/{p}", "git/{p}", "{p}")
PROJECTS = ("app", "api", "web", "cli-tool", "ledger", "shop", "infra", "docs-site", "ml-pipeline", "bot",
            "parser", "dashboard", "auth-service", "mobile", "sdk", "scraper", "game", "blog", "etl", "notes")  # fmt: skip
HARNESSES = ("claude-code", "pi", "codex", "opencode")


def make_context(rng, *, os_name=None, harness=None, subdir_chance=0.2):
    """A deterministic synthetic context drawn from `rng` (a random.Random)."""
    user = rng.choice(USERS)
    os_name = os_name or rng.choice(("linux", "linux", "macos"))
    home = f"/Users/{user}" if os_name == "macos" else f"/home/{user}"
    root = f"{home}/" + rng.choice(LAYOUTS).format(p=rng.choice(PROJECTS))
    cwd = root + rng.choice(("/src", "/tests", "/scripts")) if rng.random() < subdir_chance else root
    return {
        "harness": harness or rng.choice(HARNESSES),
        "os": os_name,
        "shell": "zsh" if os_name == "macos" else "bash",
        "cwd": cwd,
        "project_root": root,
        "home": home,
        "user": user,
    }
