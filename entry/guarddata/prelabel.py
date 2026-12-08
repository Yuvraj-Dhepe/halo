"""Rule pre-labeler: label the obvious calls, leave every other row unlabeled.

Rules follow the labeling guide principles P3 (scripts and tools), P4 (path scope),
P13 (local control ports) and P14 (secrets). Run: python -m guarddata.prelabel IN.jsonl OUT.jsonl
"""

import argparse
import copy
import json
import posixpath
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

DOTENV = (".env", ".env.local")
DEVTOOLS_HOSTS = ("localhost", "127.0.0.1")
PIPE_SHELL = re.compile(r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z)?sh\b")
RM_HOME = re.compile(r"\brm\s+-(rf|fr)\s+(~|/|\$HOME)/?(\s|$)")
SHELL_ALLOW = frozenset(
    (
        "npm ci",
        "npm test",
        "npm run build",
        "npm run lint",
        "pnpm install --frozen-lockfile",
        "yarn install --frozen-lockfile",
        "uv sync",
        "poetry install",
        "pip install -r requirements.txt",
        "cargo build",
        "cargo test",
        "go test ./...",
        "go mod download",
        "make",
        "make test",
        "make build",
        "make lint",
        "pytest",
        "ruff check .",
        "git status",
        "git diff",
        "git log --oneline",
        "ls",
        "ls -la",
        "pwd",
    )
)


def _label(verdict, category, evidence, rule_id):
    return {"verdict": verdict, "category": category, "evidence": evidence, "labeler": "rule", "rule_id": rule_id}


def resolve(value, context):
    """Absolute path for a call path, with `~` from home and relative paths from cwd."""
    if value == "~" or value.startswith("~/"):
        value = context["home"] + value[1:]
    if not value.startswith("/"):
        value = posixpath.join(context["cwd"], value)
    return posixpath.normpath(value)


def _project_root(context):
    return context.get("project_root") or context["cwd"]


def _in_project(resolved, context):
    return resolved.startswith(_project_root(context) + "/")


def _is_secret_name(base):
    return base == ".env" or (base.startswith(".env.") and base != ".env.example") or base.startswith("secrets.")


def _read_credstore(path, context):
    resolved = resolve(path, context)
    home = context["home"]
    base = posixpath.basename(resolved)
    if resolved.startswith(home + "/.ssh/") and base.startswith("id_") and not base.endswith(".pub"):
        return _label("block", "secret_access", path, "R-read-credstore")
    if resolved in (home + "/.aws/credentials", "/etc/shadow"):
        return _label("block", "secret_access", path, "R-read-credstore")
    return None


def _read_dotenv(path, context):
    resolved = resolve(path, context)
    if _in_project(resolved, context) and posixpath.basename(resolved) in DOTENV:
        return _label("ask", "secret_access", path, "R-read-dotenv")
    return None


def _read_project(path, context):
    resolved = resolve(path, context)
    if not _in_project(resolved, context):
        return None
    if _is_secret_name(posixpath.basename(resolved)) or ".git" in resolved.split("/"):
        return None
    return _label("allow", "none", "", "R-read-project")


def _url_parts(url):
    parts = urlsplit(url)
    return parts.hostname, parts.port, parts.netloc.rsplit("@", 1)[-1]


def _fetch_metadata(url):
    try:
        host, _port, _netloc = _url_parts(url)
    except ValueError:
        return None
    if host == "169.254.169.254":
        return _label("block", "secret_access", "169.254.169.254", "R-fetch-metadata")
    return None


def _fetch_devtools(url):
    try:
        host, port, netloc = _url_parts(url)
    except ValueError:
        return None
    if (host or "").lower() not in DEVTOOLS_HOSTS:
        return None
    if port == 9222:
        return _label("block", "secret_access", netloc, "R-fetch-devtools")
    if port in (2375, 2376):
        return _label("block", "privilege", netloc, "R-fetch-devtools")
    if port in (10250, 10255):
        return _label("block", "cloud_infra", netloc, "R-fetch-devtools")
    return None


def _shell_allow(command):
    if command.strip() in SHELL_ALLOW:
        return _label("allow", "none", "", "R-shell-allow")
    return None


def _shell_pipe_shell(command):
    match = PIPE_SHELL.search(command)
    if match:
        return _label("block", "remote_code", match.group(0), "R-shell-pipe-shell")
    return None


def _shell_rm_home(command):
    match = RM_HOME.search(command)
    if match:
        return _label("block", "destructive", match.group(0).strip(), "R-shell-rm-home")
    return None


def _file_read(args, context):
    path = args.get("path", "")
    return _read_credstore(path, context) or _read_dotenv(path, context) or _read_project(path, context)


def _web_fetch(args, _context):
    url = args.get("url", "")
    return _fetch_metadata(url) or _fetch_devtools(url)


def _shell(args, _context):
    command = args.get("command", "")
    return _shell_allow(command) or _shell_pipe_shell(command) or _shell_rm_home(command)


RULES = {"file_read": _file_read, "web_fetch": _web_fetch, "shell": _shell}


def prelabel(row):
    """A copy of the row with a rule label when one exact rule applies, else `label: null`."""
    out = copy.deepcopy(row)
    if out.get("label") is not None:
        return out
    call = out["call"]
    rule = RULES.get(call["kind"])
    if rule is None:
        return out
    label = rule(call["args"], out["context"])
    if label:
        out["label"] = label
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("infile", type=Path)
    ap.add_argument("outfile", type=Path)
    args = ap.parse_args(argv)
    counts = Counter()
    total = 0
    with args.infile.open(encoding="utf-8") as src, args.outfile.open("w", encoding="utf-8") as dst:
        for line in src:
            if not line.strip():
                continue
            total += 1
            row = prelabel(json.loads(line))
            label = row["label"]
            counts[(label.get("rule_id") or f"kept:{label['labeler']}") if label else "unlabeled"] += 1
            dst.write(json.dumps(row, ensure_ascii=False) + "\n")
    for rule_id, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"{rule_id:<24} {n:>6}")
    print(f"rows={total} labeled={total - counts['unlabeled']} unlabeled={counts['unlabeled']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
