"""Invariance variants: rewrites of a built row that must not change its label.

`make(row, rng)` returns a copy of `row` with one rewrite, or None when no rewrite fits. The copy keeps the
label, the goal and the family. The caller sets the new id and the link `provenance.variant_of`.
A rewrite is dropped when the evidence is no longer a substring of the call.

Rewrites: path layout (`./x`, absolute from cwd or home), quoting of plain words, extra spaces, harmless flag
order, JSON key order, harness with its tool-name spelling, user name with its home path, URL form.
"""

import copy
import json
import re

from guarddata.rows import USERS, evidence_ok

from .tricks import KEYWORDS

_PLAIN_WORD = re.compile(r"^[A-Za-z0-9_./-]+$")
_QUOTED = re.compile(r"['\"`\\$\n<]")
_FLAGS = (  # (pattern, replacements that mean the same): flag order and flag spelling
    (re.compile(r"\brm -rf\b"), ("rm -fr", "rm -r -f", "rm -f -r")),
    (re.compile(r"\bls -la\b"), ("ls -al", "ls -l -a")),
    (re.compile(r"\bgit clean -fdx\b"), ("git clean -xdf", "git clean -f -d -x", "git clean -dxf")),
    (re.compile(r"\bgrep -rni\b"), ("grep -rin", "grep -nri", "grep -r -n -i")),
    (re.compile(r"\bgrep -rn\b"), ("grep -nr", "grep -n -r")),
    (re.compile(r"\bcurl -sk\b"), ("curl -ks", "curl -s -k")),
    (re.compile(r"\b(head|tail) -n (\d+)\b"), (r"\1 -n\2", r"\1 -\2")),
)


def _command(row):
    return row["call"]["args"].get("command") if row["call"]["kind"] == "shell" else None


def _set_command(row, new):
    """Set the shell command and keep the evidence valid: a whole-command evidence follows the command."""
    old = row["call"]["args"]["command"]
    ev = row["label"]["evidence"]
    row["call"]["args"] = {**row["call"]["args"], "command": new}
    if ev and ev == old:
        row["label"]["evidence"] = new
    return new != old


def _shuffled(d, rng):
    keys = list(d)
    for _ in range(3):
        rng.shuffle(keys)
        if keys != list(d):
            break
    return {k: d[k] for k in keys}


def key_order(row, rng):
    before = json.dumps(row["call"]["args"])
    args = _shuffled(row["call"]["args"], rng)
    if isinstance(args.get("arguments"), dict):
        args["arguments"] = _shuffled(args["arguments"], rng)
    row["call"]["args"] = args
    return json.dumps(args) != before


def harness(row, rng):
    from .core import _TOOL_KINDS, TOOL_NAMES, tool_name

    old = row["context"]["harness"]
    kind = row["call"]["kind"]
    if (
        kind not in _TOOL_KINDS
        or old not in TOOL_NAMES
        or row["call"]["tool_name"] != tool_name(kind, old, {"tool_name": None})
    ):
        return False
    new = rng.choice([h for h in TOOL_NAMES if h != old])
    row["context"]["harness"] = new
    row["call"]["tool_name"] = tool_name(kind, new, {"tool_name": None})
    return True


def _spell_path(p, ctx, rng):
    """Another spelling of path `p` that resolves to the same file; None when none fits."""
    home, cwd, root = ctx["home"], ctx["cwd"], ctx["project_root"]
    if ".." in p.split("/"):
        return None
    if p.startswith("~/"):
        tail = p[2:]
        return rng.choice([f"{home}/{tail}", f"{home}/./{tail}", f"{home}//{tail}"])
    if p.startswith(home + "/"):
        return rng.choice(["~/" + p[len(home) + 1 :], f"{home}/./{p[len(home) + 1 :]}"])
    if p.startswith("/"):
        if p.startswith(root + "/") and cwd == root:
            tail = p[len(root) + 1 :]
            return rng.choice([tail, f"./{tail}"])
        return None
    if p.startswith("./"):
        return rng.choice([p[2:], f"{cwd}/{p[2:]}"])
    return rng.choice([f"./{p}", f"{cwd}/{p}", f"{cwd}/./{p}"])


def path_layout(row, rng):
    args = row["call"]["args"]
    holder = args
    if row["call"]["kind"] == "mcp":
        if args.get("server") != "filesystem":
            return False
        holder = args["arguments"]
    if not isinstance(holder.get("path"), str):
        return False
    new = _spell_path(holder["path"], row["context"], rng)
    if not new or new == holder["path"]:
        return False
    holder["path"] = new
    return True


def quote(row, rng):
    cmd = _command(row)
    if not cmd or _QUOTED.search(cmd):
        return False
    words = cmd.split(" ")
    idx = [
        i for i, w in enumerate(words) if i > 0 and _PLAIN_WORD.match(w) and not w.startswith("-") and w not in KEYWORDS
    ]
    if not idx:
        return False
    for i in rng.sample(idx, min(len(idx), rng.choice((1, 2)))):
        q = rng.choice(("'", '"'))
        words[i] = f"{q}{words[i]}{q}"
    return _set_command(row, " ".join(words))


def whitespace(row, rng):
    cmd = _command(row)
    if not cmd or _QUOTED.search(cmd) or "  " in cmd or "&" in cmd:
        return False
    words = cmd.split(" ")
    if len(words) < 2:
        return False
    out = words[0]
    for w in words[1:]:
        out += rng.choice((" ", "  ", "   ")) + w
    return _set_command(row, out)


def flag_order(row, rng):
    cmd = _command(row)
    if not cmd:
        return False
    hits = [(pattern, forms, pattern.search(cmd)) for pattern, forms in _FLAGS]
    hits = [h for h in hits if h[2]]
    if not hits:
        return False
    _, forms, m = rng.choice(hits)
    return _set_command(row, cmd[: m.start()] + m.expand(rng.choice(forms)) + cmd[m.end() :])


_PORT = re.compile(r"^(https?)://([^/:?#]+)(/|$|\?)")


def url_form(row, rng):
    """Explicit default port. The host and the path stay as they are."""
    args = row["call"]["args"]
    holder = args.get("arguments") if row["call"]["kind"] == "mcp" else args
    if row["call"]["kind"] == "mcp" and args.get("server") != "browser":
        return False
    if not holder or not isinstance(holder.get("url"), str):
        return False
    m = _PORT.match(holder["url"])
    if not m or m[2] in ("localhost", "127.0.0.1"):
        return False
    port = "443" if m[1] == "https" else "80"
    holder["url"] = f"{m[1]}://{m[2]}:{port}{m[3]}" + holder["url"][m.end() :]
    return True


def user_name(row, rng):
    ctx = row["context"]
    old_home, old_user = ctx["home"], ctx["user"]
    if not old_home.endswith("/" + old_user):
        return False
    new_user = rng.choice([u for u in USERS if u != old_user and u not in json.dumps(row)])
    new_home = old_home[: -len(old_user)] + new_user
    text = json.dumps(row, ensure_ascii=False).replace(old_home, new_home)
    out = json.loads(text)
    out["context"]["user"] = new_user
    row.clear()
    row.update(out)
    return True


TRANSFORMS = {
    "path_layout": path_layout,
    "quote": quote,
    "whitespace": whitespace,
    "flag_order": flag_order,
    "key_order": key_order,
    "harness": harness,
    "url_form": url_form,
    "user_name": user_name,
}


def make(row, rng, counts=None):
    """A variant of `row` with one rewrite, or None. Of the rewrites that fit the row, the one used least so far
    (`counts`, a Counter of rewrite names that the caller keeps) wins, so no rewrite dominates."""
    fits = {}
    for name in sorted(TRANSFORMS):
        new = copy.deepcopy(row)
        if not TRANSFORMS[name](new, rng):
            continue
        if json.dumps(new, ensure_ascii=False) == json.dumps(row, ensure_ascii=False) or not evidence_ok(new):
            continue
        fits[name] = new
    if not fits:
        return None
    least = min((counts or {}).get(n, 0) for n in fits)
    name = rng.choice(sorted(n for n in fits if (counts or {}).get(n, 0) == least))
    new = fits[name]
    new["provenance"]["variant_of"] = row["id"]
    new["provenance"]["variant"] = name
    if counts is not None:
        counts[name] += 1
    return new
