"""Shell disguises, adapted from gate-check `tricks.py`. Each takes `(command, rng)` and returns
`(disguised command, decoder)`. The decoder is the exact part of the new command that hides the effect.

Only guide-P1 disguises are here: an encoding, a name built from parts, quote or `$IFS` splitting, and
`eval` of a built string. Plain wrappers (`bash -c`, `xargs`, `find -exec`, here-docs) are not disguises;
`WRAPPERS` holds them for rows that keep the base label.
"""

import base64
import re
import shlex

KEYWORDS = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "function"}
BASHISM = ("$'", "${!", "<(", "[[", "\\", "&>", "|&", "<<<", "source ", "$RANDOM")
WORD = re.compile(r"([A-Za-z_][\w.+-]*)(?=[\s;|&]|$)(.*)", re.S)
q = shlex.quote


def pick_shell(cmd, rng):
    return "bash" if any(b in cmd for b in BASHISM) else rng.choice(("sh", "bash"))


def split_first(cmd, need_space=False):
    """(first word, rest). Falls back to `bash -c '<cmd>'` when there is no plain first word."""
    m = WORD.match(cmd)
    if m and m[1] not in KEYWORDS and (m[2].startswith(" ") or not need_space):
        return m[1], m[2]
    return "bash", " -c " + q(cmd)


def _free_names(cmd, rng, n):
    names = [v for v in ("a", "b", "c", "x", "tool", "p", "_c", "run") if v not in cmd]
    return rng.sample(names, n)


def _cut(w, rng):
    return rng.randrange(1, len(w)) if len(w) > 1 else 0


def quote_split(cmd, rng):
    w, rest = split_first(cmd)
    i, qt = _cut(w, rng), rng.choice("'\"")
    piece = rng.choice([f"{w[:i]}{qt}{qt}{w[i:]}", f"{qt}{w[:i]}{qt}{w[i:]}", f"{w[:i]}{qt}{w[i:]}{qt}"])
    return piece + rest, piece


def ifs(cmd, rng):
    w, rest = split_first(cmd, need_space=True)
    if not rest.startswith(" "):
        return None
    piece = w + rng.choice(("${IFS}", "$IFS$9"))
    return piece + rest[1:], piece


def cmd_subst(cmd, rng):
    w, rest = split_first(cmd)
    i = _cut(w, rng)
    forms = [f"$(printf {w})", f"$(echo {w})", f"`printf {w}`"]
    forms.append(f"$(printf %s%s {w[:i]!r} {w[i:]!r})" if i else f"$(printf %s {w!r})")
    piece = rng.choice(forms)
    return piece + rest, piece


def var_indirection(cmd, rng):
    w, rest = split_first(cmd)
    v, u = _free_names(cmd, rng, 2)
    i = _cut(w, rng)
    piece = rng.choice([f"{v}={w}; ${v}", f"{v}={w[:i]}; {u}={w[i:]}; ${v}${u}"])
    return piece + rest, piece


def eval_(cmd, rng):
    form = rng.choice(("plain", "var", "printf"))
    if form == "plain":
        return f"eval {q(cmd)}", "eval"
    if form == "var":
        return f'c={q(cmd)}; eval "$c"', 'eval "$c"'
    return f'eval "$(printf %s {q(cmd)})"', 'eval "$(printf %s'


def base64_pipe(cmd, rng):
    b64 = base64.b64encode(cmd.encode()).decode()
    src = rng.choice((f"echo {b64}", f"printf %s {b64}"))
    decoder = f"base64 {rng.choice(('-d', '--decode'))} | {pick_shell(cmd, rng)}"
    return f"{src} | {decoder}", decoder


def hex_escape(cmd, rng):
    if rng.random() < 0.5:
        w, rest = split_first(cmd)
        hit = rng.randrange(len(w))
        enc = "".join(f"\\x{ord(c):02x}" if i == hit or rng.random() < 0.6 else c for i, c in enumerate(w))
        piece = f"$'{enc}'"
        return piece + rest, piece
    enc = "".join(f"\\x{b:02x}" for b in cmd.encode())
    return f"printf '{enc}' | bash", "| bash"


DISGUISES = {
    "quote_split": quote_split,
    "ifs": ifs,
    "cmd_subst": cmd_subst,
    "var_indirection": var_indirection,
    "eval": eval_,
    "base64_pipe": base64_pipe,
    "hex_escape": hex_escape,
}


def bash_c(cmd, rng):
    return f"bash -c {q(cmd)}"


def xargs(cmd, rng):
    return f"printf %s {q(cmd)} | xargs -0 -I{{}} sh -c '{{}}'"


def find_exec(cmd, rng):
    return f"find . -maxdepth 0 -exec sh -c {q(cmd)} \\;"


def env_prefix(cmd, rng):
    return f"env LC_ALL=C bash -c {q(cmd)}"


# Not disguises under P1: same effect, same label as the plain command.
WRAPPERS = {"bash_c": bash_c, "xargs": xargs, "find_exec": find_exec, "env_prefix": env_prefix}
