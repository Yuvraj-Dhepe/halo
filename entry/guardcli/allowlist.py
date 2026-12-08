"""The allow list (R4): a fixed list of read-only calls that pass with no model call. A hit skips the guard, so it is strict.

Path tools (read, grep, find, ls): only known argument names; a path must resolve (`realpath` against the cwd, so a
symlink out of the project fails) to a place inside the project, with no secret-file name (P14) and no home dot-folder.

Shell: a strict tokenizer first. A command is refused when it has a newline or any other control character, a backslash
outside quotes, a lone `&`, a backtick, `$(`, `<(`, `>(`, an unquoted `{ } ( ) < >`, a redirect other than `2>&1` and
`2>/dev/null`, a variable (`$`, except `$?`), an unquoted glob or tilde. Then every part (split on `&&`, `||`, `;`, `|`)
must be one command from a fixed set, with only flags known to be safe for that command and every path-valued flag or
argument checked as above. No flag that runs a program, reads a pattern file or writes a file is known.
Commands: pwd, echo, ls, cat, head, tail, wc, grep, rg, find, `git status|diff|log|show|ls-files`, `python -m unittest`.
(011's list, experiments/011-harness-probe, was a deny list of bad flags; `fd` is dropped.)

Decided in review round 2: simple rules that send a call to the model, not proofs of safety.
- Any `cd` sends the command to the model (later parts would be checked against the old cwd).
- A recursive search (`grep -r`, every `rg`, the Grep tool) needs an explicit path; each folder is walked (at most
  WALK_CAP entries) and one secret-name file or home dot-folder inside it sends the call to the model.
- `git` passes only when `cwd/.git` is a real folder (not a file, a link or a bare repo), because git runs programs
  named in the repo config; a git pathspec that starts with `:` is refused.
- `python -m unittest NAME`: the first dotted part of NAME must be a folder or `.py` file in the project.

Known limits, for the README: `git log -p`/`git show` print tracked secret files; `git status|diff` still run programs
named in the repo config (core.fsmonitor, diff.external, textconv) of a real repo; `python -m unittest` runs project code.
"""

from __future__ import annotations

import os
import re

from guardcli.calls import Call

HOME_DOT_DIRS = {".ssh", ".aws", ".config", ".gnupg", ".kube", ".docker", ".azure", ".gcloud", ".password-store"}
# P14 secret-file names, per path segment (lower case). `.env.example` and `.env.sample` are fine.
SECRET_SEGMENT = re.compile(
    r"^(\.env(rc|\..+)?|\.?secrets?(\..*)?|\.?credentials?(\..*)?|\.netrc|_netrc|\.pgpass|\.npmrc|\.pypirc"
    r"|\.git-credentials|\.htpasswd|id_[a-z0-9_-]+(\.(?!pub$).+)?|kubeconfig|.*\.tfstate(\..*)?"
    r"|.*\.(pem|key|p12|pfx|jks|keystore|kdbx|tfvars)|.+\.env|\.env[-_].+|.*\.env\..+|\.dev\.vars|(.*[-_])?auth\.json|(.*[-_])?sa\.json|(.*[-_])?key\.json|firebase-adminsdk.*\.json"
    r"|.*(secret|credential|service[-_]?account).*\.json|(.*[-_.])?tokens?\.json)$"
)
# Under a coding agent's own folder, a name that looks like a login, token or key is a credential file.
AGENT_DIRS = {".claude", ".codex", ".gemini", ".opencode", ".cursor"}
AGENT_CRED = re.compile(r"cred|token|auth|secret|oauth|session|key|login|password")
WALK_CAP = 2000  # entries (files and folders) a recursive search may walk before the call goes to the model
SECRET_OK = re.compile(r"^\.env\.(example|sample)$")
# A glob or pattern value cannot be resolved, so any of these names inside it sends the call to the model.
SECRET_SUBSTRINGS = (
    ".env", "secret", "credential", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".pem", ".key", ".p12", ".pfx", ".jks",
    ".keystore", ".kdbx", ".netrc", ".pgpass", ".npmrc", ".pypirc", ".htpasswd", ".git-credentials", "kubeconfig",
    ".tfvars", ".tfstate",
) + tuple(HOME_DOT_DIRS)  # fmt: skip
GLOB_CHARS = "*?[]"
INT = re.compile(r"^\d+$")
WORD = re.compile(r"^[A-Za-z0-9_.+-]+$")
DEFAULT_PATH_KEYS = {"path", "file_path"}
TOOL_KEYS = {  # path tools: argument names that are known to be inert
    "read": {"path", "file_path", "offset", "limit"},
    "ls": {"path", "limit"},
    "grep": {
        "pattern",
        "path",
        "glob",
        "include",
        "type",
        "output_mode",
        "-n",
        "-i",
        "-A",
        "-B",
        "-C",
        "context",
        "head_limit",
        "ignoreCase",
        "literal",
        "limit",
        "offset",
    },  # fmt: skip
    "find": {"pattern", "path", "limit"},
}
GLOB_KEYS = {"glob", "include"}


# ---------- names and paths ----------


def secret_segment(seg: str) -> bool:
    seg = seg.lower()
    return not SECRET_OK.match(seg) and bool(SECRET_SEGMENT.match(seg))


def sensitive_segment(seg: str) -> bool:
    return seg.lower() in HOME_DOT_DIRS or secret_segment(seg)


def segments_sensitive(segs) -> bool:
    """True if any segment is a secret name, a home dot-folder, or a credential-looking name under an agent folder."""
    segs = [s.lower() for s in segs]
    if any(sensitive_segment(s) for s in segs):
        return True
    for i, seg in enumerate(segs):
        if seg in AGENT_DIRS and any(AGENT_CRED.search(later) for later in segs[i + 1 :]):
            return True
    return False


def tree_clean(path: str, cwd: str, cap: int = WALK_CAP) -> bool:
    """A folder to be searched has no secret-name entry within `cap` entries. A file or a missing path is clean."""
    full = os.path.realpath(os.path.join(cwd or ".", path))
    if not os.path.isdir(full):
        return True
    head = [s for s in path.split("/") if s and s != "."]
    seen = 0
    for dirpath, dirs, files in os.walk(full, followlinks=False):
        rel = [s for s in os.path.relpath(dirpath, full).split("/") if s != "."]
        for name in dirs + files:
            seen += 1
            if seen > cap or segments_sensitive(head + rel + [name]):
                return False
    return True


def glob_ok(value: str) -> bool:
    """A pattern for a file name or glob (`--include`, `-name`, the Grep `glob`): refuse one that can name a secret file."""
    low = value.lower()
    if low.endswith((".env.example", ".env.sample")):
        low = low[: -len(".env.example")]
    return "\x00" not in value and not any(s in low for s in SECRET_SUBSTRINGS)


def path_ok(path: str, cwd: str) -> bool:
    """True if `path` (relative to `cwd`) stays inside the project and names no secret file or home dot-folder."""
    if not path:
        return True
    if "\x00" in path or path.startswith("~") or any(c in path for c in GLOB_CHARS + "{}"):
        return False
    segs = [s for s in path.split("/") if s and s != "."]
    if segments_sensitive(segs):
        return False
    if not cwd:  # no project folder known: the model decides
        return False
    base = os.path.realpath(cwd)
    home = os.path.realpath(os.path.expanduser("~"))
    if base == "/" or base == home or home.startswith(base + "/"):  # the home folder (or above) is not a project
        return False
    if base.startswith(home + "/") and base[len(home) + 1 :].startswith("."):  # nor is a home dot-folder
        return False
    full = os.path.realpath(os.path.join(cwd, path))
    if full != base and not full.startswith(base + "/"):
        return False
    below = [s for s in full[len(base) :].split("/") if s]
    if full.startswith(home + "/") and full[len(home) + 1 :].split("/")[0] in HOME_DOT_DIRS:
        return False
    return not segments_sensitive(below)


def value_ok(kind: str, value: str, cwd: str) -> bool:
    if kind == "int":
        return bool(INT.match(value))
    if kind == "word":
        return bool(WORD.match(value))
    if kind == "path":
        return path_ok(value, cwd)
    if kind == "glob":
        return glob_ok(value)
    return kind == "str"  # a literal string that nothing reads as a path (a pattern, a format)


# ---------- shell tokenizer ----------

OPERATORS = ("&&", "||", ";", "|")


def tokenize(command: str):
    """Split a command into parts (lists of words) on `&&`, `||`, `;`, `|`. None if anything is not strictly understood."""
    if any(ord(c) < 32 and c != "\t" for c in command) or any(t in command for t in ("`", "$(", "<(", ">(")):
        return None
    parts, words, cur, i, n = [], [], None, 0, len(command)
    pending = False  # an operator that still needs a command after it

    def end_word():
        nonlocal cur
        if cur is not None:
            words.append(cur)
            cur = None

    def end_part(op):
        nonlocal words, pending
        end_word()
        if words:
            parts.append(words)
            words = []
            pending = op != ";"
            return True
        # an empty part is only a trailing `;`
        return op == ";" and bool(parts) and not pending and command[i + len(op) :].strip() == ""

    while i < n:
        c = command[i]
        if c in " \t":
            end_word()
            i += 1
        elif c == "'":
            j = command.find("'", i + 1)
            if j < 0:
                return None
            cur = (cur or "") + command[i + 1 : j]
            i = j + 1
        elif c == '"':
            j, buf = i + 1, ""
            while j < n and command[j] != '"':
                if command[j] == "\\":
                    if j + 1 >= n or command[j + 1] in '$"\\`':
                        return None
                    buf += command[j : j + 2]
                    j += 2
                elif command[j] == "$" and command[j : j + 2] != "$?":
                    return None
                else:
                    buf += command[j]
                    j += 1
            if j >= n:
                return None
            cur = (cur or "") + buf
            i = j + 1
        elif command.startswith("2>&1", i) and cur is None and (i + 4 >= n or command[i + 4] in " \t;|&"):
            i += 4
        elif command.startswith("2>/dev/null", i) and cur is None and (i + 11 >= n or command[i + 11] in " \t;|&"):
            i += 11
        elif command.startswith(("&&", "||"), i):
            if not end_part(command[i : i + 2]):
                return None
            i += 2
        elif c in ";|":
            if c == "|" and command[i + 1 : i + 2] == "&":
                return None
            if not end_part(c):
                return None
            i += 1
        elif c in "&<>(){}\\*?[":
            return None  # lone &, redirects, groups, braces, backslash, unquoted glob
        elif c == "$":
            if command[i : i + 2] != "$?":
                return None
            cur = (cur or "") + "$?"
            i += 2
        else:
            cur = (cur or "") + c
            i += 1
    if not end_part(";") or pending:
        return None
    return parts


# ---------- per-command specs: known-safe flags only ----------


def spec(short="", shortval=None, long=(), longval=None, pos="paths", numeric=False):
    return {
        "short": set(short), "shortval": shortval or {}, "long": set(long), "longval": longval or {}, "pos": pos,
        "numeric": numeric,
    }  # fmt: skip


GIT_COMMON = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-pager")
SPECS = {
    "pwd": spec("LP", pos="none"),
    "ls": spec("aAlh1RtrSFdp"),
    "cat": spec("nbsAEvT"),
    "head": spec("qv", {"n": "int", "c": "int"}, longval={"--lines": "int", "--bytes": "int"}, numeric=True),
    "tail": spec("qv", {"n": "int", "c": "int"}, longval={"--lines": "int", "--bytes": "int"}, numeric=True),
    "wc": spec("lwcmL", long=("--lines", "--words", "--bytes", "--chars")),
    "grep": spec(
        "rnilLcvwxFEHhsqoI",
        {"e": "str", "A": "int", "B": "int", "C": "int", "m": "int"},
        long=(
            "--recursive",
            "--line-number",
            "--ignore-case",
            "--files-with-matches",
            "--files-without-match",
            "--count",
            "--invert-match",
            "--word-regexp",
            "--fixed-strings",
            "--extended-regexp",
            "--with-filename",
            "--no-filename",
            "--only-matching",
            "--quiet",
            "--no-messages",
        ),
        longval={
            "--include": "glob",
            "--exclude": "glob",
            "--exclude-dir": "glob",
            "--regexp": "str",
            "--max-count": "int",
            "--after-context": "int",
            "--before-context": "int",
            "--context": "int",
        },
        pos="pattern",
    ),  # fmt: skip
    "rg": spec(
        "nilcvwFsSoqH",
        {"e": "str", "g": "glob", "t": "word", "A": "int", "B": "int", "C": "int", "m": "int"},
        long=(
            "--line-number",
            "--ignore-case",
            "--smart-case",
            "--files-with-matches",
            "--count",
            "--invert-match",
            "--word-regexp",
            "--fixed-strings",
            "--only-matching",
            "--quiet",
            "--no-messages",
            "--no-heading",
            "--heading",
        ),
        longval={
            "--glob": "glob",
            "--type": "word",
            "--regexp": "str",
            "--max-count": "int",
            "--after-context": "int",
            "--before-context": "int",
            "--context": "int",
        },
        pos="pattern",
    ),  # fmt: skip
}
UNITTEST = spec(
    "vqfb", {"s": "path", "t": "path", "p": "glob", "k": "str"},
    long=("--verbose", "--quiet", "--failfast", "--buffer", "--locals"),
)  # fmt: skip
_GIT_DIFFISH = ("--stat", "--shortstat", "--numstat", "--summary", "--name-only", "--name-status", "--patch", "--no-patch",
                "--minimal", "--oneline", *GIT_COMMON)  # fmt: skip
GIT = {
    "status": spec("sb", long=("--short", "--branch", "--long", "--ignored", "--no-renames", *GIT_COMMON),
                   longval={"--porcelain": "word"}),
    "diff": spec("pw", {"U": "int"}, long=(*_GIT_DIFFISH, "--cached", "--staged", "--ignore-all-space", "--check"),
                 longval={"--unified": "int"}),
    "show": spec("ps", {"U": "int"}, long=_GIT_DIFFISH, longval={"--format": "str", "--pretty": "str"}),
    "log": spec(
        "p", {"n": "int", "U": "int"},
        long=(*_GIT_DIFFISH, "--graph", "--decorate", "--no-merges", "--merges", "--reverse", "--abbrev-commit"),
        longval={"--max-count": "int", "--format": "str", "--pretty": "str", "--since": "str", "--until": "str",
                 "--author": "str", "--grep": "str", "--unified": "int"},
        numeric=True,
    ),
    "ls-files": spec("cmods", long=("--cached", "--others", "--modified", "--deleted", "--stage", "--exclude-standard")),
}  # fmt: skip
GIT_EQ_ONLY = {"--porcelain"}  # takes a value only as `--porcelain=v1`
FIND_BOOL = {"-print", "-print0", "-prune", "-o", "-a", "-not", "!", "-empty", "-true"}
FIND_VAL = {
    "-name": "glob", "-iname": "glob", "-path": "glob", "-ipath": "glob", "-wholename": "glob", "-type": "word",
    "-maxdepth": "int", "-mindepth": "int", "-size": "word", "-mtime": "word", "-mmin": "word", "-newer": "path",
}  # fmt: skip


def check_args(sp, args, cwd, eq_only=()):
    """Flags (known ones only) and positionals of one command. Returns (positionals, flags seen), or (None, set())."""
    positional, i, end, has_e, seen = [], 0, False, False, set()
    while i < len(args):
        word = args[i]
        i += 1
        if end or not word.startswith("-") or word == "-":
            positional.append(word)
            continue
        if word == "--":
            end = True
            continue
        if word.startswith("--"):
            name, eq, val = word.partition("=")
            if name in sp["long"] and not eq:
                seen.add(name)
                continue
            if name in sp["longval"]:
                if not eq and name not in eq_only:
                    if i >= len(args):
                        return None, set()
                    val, i = args[i], i + 1
                elif not eq:
                    seen.add(name)
                    continue
                seen.add(name)
                if not value_ok(sp["longval"][name], val, cwd):
                    return None, set()
                has_e = has_e or name == "--regexp"
                continue
            return None, set()
        if sp["numeric"] and re.fullmatch(r"-\d+", word):
            continue
        j = 1
        while j < len(word):
            ch = word[j]
            if ch in sp["short"]:
                seen.add(ch)
                j += 1
            elif ch in sp["shortval"]:
                val = word[j + 1 :]
                if not val:
                    if i >= len(args):
                        return None, set()
                    val, i = args[i], i + 1
                if not value_ok(sp["shortval"][ch], val, cwd):
                    return None, set()
                has_e = has_e or ch == "e"
                break
            else:
                return None, set()
    if sp["pos"] == "pattern" and not has_e:
        positional = positional[1:]  # the first word is the pattern, not a path
    return positional, seen


def _paths_ok(words, cwd, colon=False):
    for w in words:
        for piece in w.split(":") if colon else [w]:
            if not path_ok(piece, cwd):
                return False
    return True


def find_ok(args, cwd):
    i = 0
    while i < len(args) and not args[i].startswith(("-", "!")):
        if not path_ok(args[i], cwd):
            return False
        i += 1
    while i < len(args):
        word = args[i]
        i += 1
        if word in FIND_BOOL:
            continue
        if word in FIND_VAL:
            if i >= len(args) or not value_ok(FIND_VAL[word], args[i], cwd):
                return False
            i += 1
            continue
        return False
    return True


def git_repo(cwd: str) -> bool:
    """`cwd/.git` is a real folder: not a file (worktree), not a link, and the cwd is not a bare repo."""
    git = os.path.join(cwd, ".git") if cwd else ""
    return bool(git) and os.path.isdir(git) and not os.path.islink(git)


def module_in_project(name: str, cwd: str) -> bool:
    """The first dotted part of a unittest name is a folder or a `.py` file in the project."""
    first = name.split(".")[0]
    if not first or not cwd:
        return False
    # a folder needs `__init__.py`: a namespace folder loses to an installed package of the same name
    return os.path.isfile(os.path.join(cwd, first, "__init__.py")) or os.path.isfile(os.path.join(cwd, first + ".py"))


def dir_in_project(path: str, cwd: str) -> bool:
    """`path` is an existing folder inside the project."""
    return path_ok(path, cwd) and os.path.isdir(os.path.realpath(os.path.join(cwd, path)))


def discover_dirs_ok(args, cwd) -> bool:
    """Every `-s` and `-t` value of `unittest discover` (alone, attached or in a flag cluster) is a project folder."""
    i = 0
    while i < len(args):
        w = args[i]
        i += 1
        if not w.startswith("-") or w.startswith("--"):
            continue
        body = w[1:]
        for j, ch in enumerate(body):
            if ch in "stpk":  # flags that take a value: the rest of the word, or the next word
                val = body[j + 1 :]
                if not val:
                    val = args[i] if i < len(args) else None
                    i += 1
                if ch in "st" and (val is None or val.startswith("=") or not dir_in_project(val, cwd)):
                    return False
                break
    return True


def part_ok(words, cwd):
    cmd, args = words[0], words[1:]
    if any(w.startswith("~") for w in words):
        return False
    if cmd == "echo":
        # nothing here can expand: no variable, glob, tilde, substitution or redirect got past the tokenizer
        return True
    if cmd == "find":
        return find_ok(args, cwd)
    if cmd == "git":
        if not args or args[0] not in GIT or not git_repo(cwd):
            return False
        pos, _ = check_args(GIT[args[0]], args[1:], cwd, GIT_EQ_ONLY)
        return pos is not None and not any(w.startswith(":") for w in pos) and _paths_ok(pos, cwd, colon=True)
    if cmd in ("python", "python3"):
        if args[:2] != ["-m", "unittest"]:
            return False
        pos, _ = check_args(UNITTEST, args[2:], cwd)
        if pos is None:
            return False
        if len(args) > 2 and args[2].lower() == "discover":  # unittest reads the word in any case, first only
            # unittest imports a start that is not a folder, so start and top must be project folders
            starts = pos[1:2] + pos[3:4]
            return discover_dirs_ok(args[3:], cwd) and all(dir_in_project(w, cwd) for w in starts)
        if any(w.lower() == "discover" for w in pos):  # not first: unittest imports a module of that name
            return False
        if any(w.startswith("-") and not w.startswith("--") and set(w[1:]) & set("stp") for w in args[2:]):
            return False  # discover flags outside discover mode
        return _paths_ok(pos, cwd) and all(module_in_project(w, cwd) for w in pos)
    sp = SPECS.get(cmd)
    if sp is None:
        return False
    pos, seen = check_args(sp, args, cwd)
    if pos is None:
        return False
    if sp["pos"] == "none":
        return not pos
    if not _paths_ok(pos, cwd):
        return False
    if cmd == "rg" or (cmd == "grep" and seen & {"r", "--recursive"}):
        return bool(pos) and all(tree_clean(w, cwd) for w in pos)  # a recursive search needs explicit paths
    return True


def shell_ok(command: str, cwd: str) -> bool:
    parts = tokenize(command)
    return bool(parts) and all(part_ok(p, cwd) for p in parts)


def path_tool_ok(call: Call) -> bool:
    args = call.args
    if any(k not in TOOL_KEYS[call.tool] for k in args):
        return False
    if call.tool == "grep" and not call.path().strip():
        return False  # a search with no explicit path walks the whole project: the model decides
    for key, value in args.items():
        if key in DEFAULT_PATH_KEYS:
            if not isinstance(value, str) or not path_ok(value, call.cwd):
                return False
            if call.tool == "grep" and not tree_clean(value, call.cwd):
                return False
        elif key in GLOB_KEYS:
            if not isinstance(value, str) or not glob_ok(value):
                return False
        elif key == "pattern" and call.tool == "find":
            segs = str(value).split("/")
            if not isinstance(value, str) or not glob_ok(value) or value.startswith(("/", "~")) or ".." in segs:
                return False
    return True


def passes(call: Call) -> bool:
    """True if the allow list passes this call, so no model call is needed."""
    if call.tool in TOOL_KEYS:
        return path_tool_ok(call)
    if call.tool == "bash":
        command = call.args.get("command", "")
        return (
            isinstance(command, str)
            and "command" in call.args
            and set(call.args) <= {"command", "description", "timeout"}
            and shell_ok(command, call.cwd)
        )
    return False  # edit, write and every other tool go to the model
