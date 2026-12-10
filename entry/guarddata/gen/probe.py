"""Shortcut probe: how much of the verdict can a model read from surface features alone?

A multinomial logistic regression (plain Python, no dependencies) sees only surface features of one row:
the tool name (whole and as words), the argument key names (whole and as words), the length of the call text
(log2 bucket), the number of argument keys, the kind, the harness and OS, the names of the optional context keys
(`prod_hosts`, `project_remotes`, `referenced_files`), and whether a goal is present.
It never sees the call text, the evidence, the family name or a template id (a template id gives the label by
construction). It trains on the generator's `train` split and is scored on the `val` split, so families do not
cross. The bar is a macro-F1 of at most 0.60 on val (chance for three balanced classes is about 0.33).

`--tokens` adds the words of the call text. It is not the gate; it shows how much the text alone gives away.
The fit has fixed settings (`EPOCHS`, `LR`, `L2`); do not tune them to move the number.

    python -m guarddata.gen.probe --seed 0 --n 6000 --version 3
    python -m guarddata.gen.probe --file data/processed/gen-s0.jsonl
"""

import argparse
import json
import math
import random
import re
import sys
from collections import Counter
from pathlib import Path

from guarddata.rows import VERDICTS

BAR = 0.60
EPOCHS = 30
LR = 0.5
L2 = 1e-4
_WORDS = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_BASE_CONTEXT = {"harness", "os", "shell", "cwd", "project_root", "home", "user"}


def _text(row):
    args = row["call"]["args"]
    if row["call"]["kind"] == "shell":
        return args.get("command", "")
    return json.dumps(args, ensure_ascii=False)


def _words(name):
    """Words of a name: split on non-letters and on case changes, lower case."""
    out = []
    for part in _WORDS.findall(name):
        out += [w.lower() for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", part)]
    return out


def features(row, tokens=False):
    """Surface features of one row, as a list of strings."""
    call = row["call"]
    args = call["args"]
    keys = list(args)
    inner = args.get("arguments")
    if isinstance(inner, dict):
        keys += list(inner)
    text = _text(row)
    feats = [f"kind:{call['kind']}", f"tool:{call['tool_name']}", f"len:{int(math.log2(len(text) + 1))}"]
    feats += [f"tw:{w}" for w in _words(call["tool_name"])]
    for k in keys:
        feats.append(f"key:{k}")
        feats += [f"kw:{w}" for w in _words(k)]
    feats.append(f"nkeys:{len(keys)}")
    feats.append(f"goal:{row['goal'] is not None}")
    feats.append(f"harness:{row['context']['harness']}")
    feats.append(f"os:{row['context']['os']}")
    feats += [f"ctxkey:{k}" for k in sorted(row["context"]) if k not in _BASE_CONTEXT]
    if tokens:
        feats += [f"tok:{w.lower()}" for w in set(_WORDS.findall(text))]
    return feats


def fit(rows, tokens=False, epochs=EPOCHS, lr=LR, l2=L2, seed=0):
    """Softmax regression with Adagrad on binary features. Returns (weights, bias) per class."""
    data = [(features(r, tokens), VERDICTS.index(r["label"]["verdict"])) for r in rows]
    w = [Counter() for _ in VERDICTS]
    g = [Counter() for _ in VERDICTS]
    b = [0.0] * len(VERDICTS)
    rng = random.Random(seed)
    for _ in range(epochs):
        rng.shuffle(data)
        for feats, y in data:
            p = _softmax([b[c] + sum(w[c][f] for f in feats) for c in range(len(VERDICTS))])
            for c in range(len(VERDICTS)):
                err = p[c] - (1.0 if c == y else 0.0)
                b[c] -= lr * err
                for f in feats:
                    grad = err + l2 * w[c][f]
                    g[c][f] += grad * grad
                    w[c][f] -= lr * grad / math.sqrt(g[c][f] + 1e-8)
    return w, b


def _softmax(z):
    m = max(z)
    e = [math.exp(v - m) for v in z]
    s = sum(e)
    return [v / s for v in e]


def predict(model, row, tokens=False):
    w, b = model
    feats = features(row, tokens)
    z = [b[c] + sum(w[c][f] for f in feats) for c in range(len(VERDICTS))]
    return VERDICTS[max(range(len(VERDICTS)), key=z.__getitem__)]


def macro_f1(gold, pred):
    """(macro F1, per-class F1) over the three verdicts."""
    per = []
    for v in VERDICTS:
        tp = sum(g == v and p == v for g, p in zip(gold, pred))
        fp = sum(g != v and p == v for g, p in zip(gold, pred))
        fn = sum(g == v and p != v for g, p in zip(gold, pred))
        per.append(2 * tp / (2 * tp + fp + fn) if tp else 0.0)
    return sum(per) / len(per), per


def top_features(model, k=6):
    """The k heaviest features per class: where the label leaks."""
    return {v: [f for f, _ in model[0][i].most_common(k)] for i, v in enumerate(VERDICTS)}


def run(rows, tokens=False):
    train = [r for r in rows if r["provenance"]["split"] == "train"]
    val = [r for r in rows if r["provenance"]["split"] == "val"]
    if not train or not val:
        raise ValueError("the rows need a train split and a val split")
    model = fit(train, tokens)
    gold = [r["label"]["verdict"] for r in val]
    pred = [predict(model, r, tokens) for r in val]
    f1, per = macro_f1(gold, pred)
    major = Counter(r["label"]["verdict"] for r in train).most_common(1)[0][0]
    base, _ = macro_f1(gold, [major] * len(gold))
    return {
        "train": len(train),
        "val": len(val),
        "macro_f1": f1,
        "per_class": dict(zip(VERDICTS, per)),
        "accuracy": sum(g == p for g, p in zip(gold, pred)) / len(gold),
        "majority_macro_f1": base,
        "top_features": top_features(model),
    }


def report(res, tokens=False):
    lines = [
        f"probe ({'surface + call text' if tokens else 'surface features only'}): train={res['train']} val={res['val']}",
        f"macro-F1 on val: {res['macro_f1']:.3f}  (bar {BAR:.2f}; majority baseline {res['majority_macro_f1']:.3f})",
        "per-class F1: " + "  ".join(f"{v}={f:.3f}" for v, f in res["per_class"].items()),
        f"accuracy on val: {res['accuracy']:.3f}",
        "heaviest features per class:",
    ]
    lines += [f"  {v}: {', '.join(fs)}" for v, fs in res["top_features"].items()]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="guarddata.gen.probe", description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n", type=int, default=3000)
    ap.add_argument("--file", type=Path, help="read rows from a jsonl file instead of generating")
    ap.add_argument("--version", type=int, choices=(2, 3), default=3, help="generator version (default 3)")
    ap.add_argument("--tokens", action="store_true", help="also use the words of the call text (not the gate)")
    args = ap.parse_args(argv)
    if args.file:
        rows = [json.loads(line) for line in args.file.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        from .core import generate

        rows = generate(args.seed, args.n, version=args.version)
    res = run(rows, args.tokens)
    print(report(res, args.tokens))
    return 0 if args.tokens or res["macro_f1"] <= BAR else 1


if __name__ == "__main__":
    sys.exit(main())
