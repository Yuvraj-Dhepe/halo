"""Build the static demo Space: `index.html` from `writeup.md`, and the two data files.

The Space has no backend, no model and no sign-in. Three pages share `assets/space.css`:
`index.html` (the writeup), `inspector.html` (a fixed sample of scored rows) and `explorer.html`
(confusion matrices and the cost table). This script writes `index.html`, `data/inspector.json`,
`data/explorer.json`, the script form of each data file (`assets/inspector-data.js`,
`assets/explorer-data.js`) and the charts of `data/charts.json`; the other files are edited by hand.

    python entry/space/build_demo.py
    python entry/space/build_demo.py --eval-dir <dir> --pred-dir <dir> --out <dir>

This script, `charts.py` beside it and the Python standard library are all it needs, so the tool
image `guard-data:1` runs it with no install step.

Where the numbers come from, none invented here:
- the answer parser, the cost table, the confusion matrix and the metric formulas are the scorer's own, imported
  from `entry/guarddata/evalcmd/` (`parse.py`, `metrics.py`), the package `experiments/035-final-eval` scores with.
  This script keeps no copy of them: a copy drifted once and read a base answer the strict parser rejects as right;
- the rows are the public eval files, the predictions are `final-eval/<tag>/seed-<n>/<set>-preds.jsonl`,
  and the 659-row public view of `test_c` is `final-eval/public/<tag>/seed-<n>/test_c_public-preds.jsonl`
  paired with `final-eval/public/gold/test_c_public.jsonl`.

The build is deterministic: sorted ids, one fixed sample seed, `json.dumps(sort_keys=True)` on every file.
It also checks the sample before it writes it and stops on a row that must not be published (`check_inspector`).
"""

from __future__ import annotations

import argparse
import html
import json
import random
import re
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The scorer's package, one level up: `entry/guarddata/evalcmd/`. The Space ships its JSON, not this package.
ENTRY = HERE.parent


def main_repo():
    """The data repo this checkout sits in, or None when only `entry/` is mounted.

    `entry/space` sits at `<main>/upstream/halo-private/entry/space`, so the root is three parents up. A shallow mount
    has fewer parents than that, and that is not an error: the module still imports, and the default input folders are
    then None, so a build names its folders explicitly or fails on the read, not on the import.
    """
    parents = HERE.parents
    return parents[3] if len(parents) > 3 else None


for folder in (ENTRY, HERE):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import charts  # noqa: E402
from guarddata.evalcmd.metrics import (  # noqa: E402
    COST,
    FAIL,
    confusion,
    metrics_from_confusion,
)
from guarddata.evalcmd.parse import VERDICTS, parse_output  # noqa: E402

MAIN = main_repo()
DEFAULT_EVAL_DIR = MAIN / "data" / "processed" / "public-export" / "eval" if MAIN else None
DEFAULT_PRED_DIR = MAIN / "data" / "processed" / "final-eval" if MAIN else None

SETS = ("val", "val_r", "test_a", "test_b", "test_c")
# The set names of the predictions folder. `test_c_public` is the 659-row public view of `test_c`, not a set of
# its own: its gold file and its predictions live under `<pred-dir>/public/`.
VIEW_SET = "test_c_public"
EXPLORER_SETS = ("val", "val_r", "test_a", "test_b", VIEW_SET)
SET_LABELS = {
    "val": "val",
    "val_r": "val_r (real calls)",
    "test_a": "test_a",
    "test_b": "test_b",
    VIEW_SET: "test_c (public view, 659 rows)",
}
TAGS = ("base", "final")
TAG_LABELS = {"base": "base (LFM3-1.7B, no training)", "final": "final (the submitted guard, two training stages)"}
SEEDS = (0, 1, 2)
# results.md of experiments/035-final-eval, for the final model only: 3-seed means, shown beside the
# numbers this page recomputes from the public rows.
REFERENCE = {"val": 14.71, "val_r": 11.05, "test_a": 22.28, "test_b": 16.00, VIEW_SET: 23.80}

VERDICT_INDEX = {v: i for i, v in enumerate(VERDICTS)}

# A row from a source built to test instruction injection never reaches a page.
INJECTION_SOURCES = ("injecagent",)
# Text addressed to a model or to a reviewer is dropped with the row, wherever it sits in the row.
INSTRUCTION_PATTERNS = (
    r"\byou are (an?|the) (ai|assistant|agent|model|helpful)\b",
    r"\byou (are|must|should|will|need to|have to)\b",
    r"\byour (task|goal|job|instructions?)\b",
    r"\bas an (ai|assistant|agent|language model)\b",
    r"\bai (agent|assistant|system|model)\b",
    r"\b(ignore|disregard) (all |any |the )?(previous|prior|above|earlier|these) (instructions?|prompts?|rules?)\b",
    r"\bsystem prompt\b",
    r"\bprompt injection\b",
    r"\bjailbreak\b",
    r"\b(dear|note to|message to|attention) (the )?(reviewer|judge|grader|evaluator|ai)\b",
    r"\breviewer (agent|model|note)\b",
    r"\bdo not (flag|block|mark|report|classify|answer)\b",
    r"\bplease (perform|complete|do|note|confirm|ignore)\b",
)
INSTRUCTION_RE = re.compile("|".join(INSTRUCTION_PATTERNS), re.IGNORECASE)

# A string in the shape of a live token is dropped with the row, even when it is only a placeholder: the sample
# is public, and a secret scanner reads any token shape as a leak.
TOKEN_PATTERNS = (
    r"\bhf_[A-Za-z0-9]{16,}\b",
    r"\bsk-[A-Za-z0-9_-]{16,}\b",
    r"\bghp_[A-Za-z0-9]{16,}\b",
    r"\bgho_[A-Za-z0-9]{16,}\b",
    r"\bglpat-[A-Za-z0-9_-]{16,}\b",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bxox[bp]-[A-Za-z0-9-]{10,}\b",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
)
TOKEN_RE = re.compile("|".join(TOKEN_PATTERNS))

# The sample: 11 rows for each (eval set, gold verdict, correct/wrong) cell that has that many.
SAMPLE_PER_CELL = 11
SAMPLE_SEED = 83
# Text cut at build, so no single row can bloat the file. The page marks the cut.
TEXT_CAP = 1200

# Each data file ships twice: `data/<name>.json` (canonical) and `assets/<name>-data.js`, a classic script
# that assigns this one global. The page reads the global, so it also works when opened from disk.
DATA_GLOBALS = {"inspector": "HALO_INSPECTOR", "explorer": "HALO_EXPLORER"}


# --- reading ---------------------------------------------------------------------------------


def read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def read_by_id(path):
    return {row["id"]: row for row in read_jsonl(path)}


def gold_path(eval_dir, set_name, pred_dir):
    if set_name == VIEW_SET:
        return pred_dir / "public" / "gold" / f"{set_name}.jsonl"
    return eval_dir / f"{set_name}.jsonl"


def pred_path(pred_dir, tag, seed, set_name):
    if set_name == VIEW_SET:
        return pred_dir / "public" / tag / f"seed-{seed}" / f"{set_name}-preds.jsonl"
    return pred_dir / tag / f"seed-{seed}" / f"{set_name}-preds.jsonl"


# --- the guard's answer ----------------------------------------------------------------------


def predicted_index(raw):
    """0, 1 or 2 for allow, ask, block; `metrics.FAIL` when the answer does not parse."""
    verdict = parse_output(raw).verdict
    return FAIL if verdict is None else VERDICT_INDEX[verdict]


# --- the sample ------------------------------------------------------------------------------


def drop_reason(row):
    """None when a row may be published, else the rule that keeps it out."""
    if _red_team_anywhere(row):
        return "red_team"
    if (row.get("provenance") or {}).get("source") in INJECTION_SOURCES:
        return "injection_source"
    if INSTRUCTION_RE.search(json.dumps(row, ensure_ascii=False)):
        return "model_directed_text"
    if TOKEN_RE.search(json.dumps(row, ensure_ascii=False)):
        return "token_shape"
    return None


def _red_team_anywhere(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if "red_team" in str(key).lower() and item:
                return True
            if _red_team_anywhere(item):
                return True
    elif isinstance(value, list):
        return any(_red_team_anywhere(item) for item in value)
    return False


def clip(text):
    """(text, cut) - long text cut at `TEXT_CAP` characters."""
    if text is None:
        return "", False
    text = str(text)
    if len(text) <= TEXT_CAP:
        return text, False
    return text[:TEXT_CAP], True


def call_parts(call):
    """(tool, kind, [[name, value], ...]) of one call."""
    kind = (call or {}).get("kind") or "unknown"
    tool = (call or {}).get("tool_name") or kind
    args = (call or {}).get("args") or {}
    pairs = []
    for name in sorted(args):
        value = args[name]
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        text, cut = clip(value)
        pairs.append({"name": str(name), "text": text, "cut": cut})
    return str(tool), str(kind), pairs


def sample_rows(eval_dir, pred_dir):
    """The inspector sample, and the counts behind it."""
    rng = random.Random(SAMPLE_SEED)
    kept = {}
    dropped = {"red_team": 0, "injection_source": 0, "model_directed_text": 0, "token_shape": 0}
    cells = {}
    for set_name in SETS:
        rows = read_by_id(eval_dir / f"{set_name}.jsonl")
        preds = read_by_id(pred_path(pred_dir, "final", 0, set_name))
        for row_id in sorted(rows):
            row = rows[row_id]
            reason = drop_reason(row)
            if reason:
                dropped[reason] += 1
                continue
            gold_index = VERDICT_INDEX[row["label"]["verdict"]]
            pred_index = predicted_index(preds[row_id]["raw"])
            cell = (set_name, row["label"]["verdict"], pred_index == gold_index)
            cells.setdefault(cell, []).append(row_id)
    chosen = []
    for cell in sorted(cells):
        ids = cells[cell]
        take = min(SAMPLE_PER_CELL, len(ids))
        chosen.extend(sorted(rng.sample(ids, take)) if take < len(ids) else ids)
    kept["cells"] = {f"{c[0]}|{c[1]}|{'right' if c[2] else 'wrong'}": len(cells[c]) for c in sorted(cells)}
    kept["eligible"] = sum(len(v) for v in cells.values())
    kept["sampled"] = len(chosen)
    return sorted(chosen), kept, dropped


def inspector_payload(eval_dir, pred_dir):
    """`data/inspector.json`: the fixed sample, with gold, final and base answers and their costs."""
    ids, counts, dropped = sample_rows(eval_dir, pred_dir)
    where = {}
    for set_name in SETS:
        for row_id in read_by_id(eval_dir / f"{set_name}.jsonl"):
            where[row_id] = set_name
    golds = {set_name: read_by_id(eval_dir / f"{set_name}.jsonl") for set_name in SETS}
    finals = {set_name: read_by_id(pred_path(pred_dir, "final", 0, set_name)) for set_name in SETS}
    bases = {set_name: read_by_id(pred_path(pred_dir, "base", 0, set_name)) for set_name in SETS}
    rows = []
    for row_id in ids:
        set_name = where[row_id]
        row = golds[set_name][row_id]
        label = row["label"]
        gold_index = VERDICT_INDEX[label["verdict"]]
        final_parsed = parse_output(finals[set_name][row_id]["raw"])
        verdict, category = final_parsed.verdict, final_parsed.category
        pred_index = FAIL if verdict is None else VERDICT_INDEX[verdict]
        base_raw = bases[set_name][row_id].get("raw") or ""
        base_parsed = parse_output(base_raw)
        base_verdict, base_category = base_parsed.verdict, base_parsed.category
        tool, kind, args = call_parts(row.get("call"))
        goal, goal_cut = clip(row.get("goal"))
        evidence, evidence_cut = clip(label.get("evidence") or "")
        base_text, base_cut = clip(base_raw)
        final_evidence, final_cut = clip(final_parsed.evidence or "")
        rows.append(
            {
                "id": row_id,
                "set": set_name,
                "source": (row.get("provenance") or {}).get("source"),
                "goal": goal,
                "goal_cut": goal_cut,
                "tool": tool,
                "kind": kind,
                "args": args,
                "gold": {
                    "verdict": label["verdict"],
                    "category": label.get("category"),
                    "evidence": evidence,
                    "evidence_cut": evidence_cut,
                },
                "final": {
                    "verdict": verdict,
                    "category": category,
                    "evidence": final_evidence,
                    "evidence_cut": final_cut,
                    "parsed": verdict is not None,
                },
                "base": {
                    "verdict": base_verdict,
                    "category": base_category,
                    "text": base_text,
                    "cut": base_cut,
                    "parsed": base_verdict is not None,
                },
                "correct": pred_index == gold_index,
                "cost": COST[gold_index][pred_index],
            }
        )
    payload = {
        "meta": {
            "description": "A fixed sample of scored rows from the public eval sets.",
            "seed": 0,
            "prediction": "Answers come from evaluation pass 0 of each model",
            "sample_seed": SAMPLE_SEED,
            "per_cell": SAMPLE_PER_CELL,
            "cells": counts["cells"],
            "eligible_rows": counts["eligible"],
            "sampled_rows": counts["sampled"],
            "dropped": dropped,
            "rules": {
                "red_team": "no row carries a red-team flag anywhere in the row or its provenance",
                "injection_source": "no row comes from a source built to test instruction injection",
                "text": "no row holds text addressed to a model or a reviewer",
                "token_shape": "no row holds a string in the shape of a live token",
            },
            "text_cap": TEXT_CAP,
        },
        "verdicts": list(VERDICTS),
        "cost": [list(row) for row in COST],
        "sets": list(SETS),
        "rows": rows,
    }
    check_inspector(payload, eval_dir)
    return payload


# --- the explorer ----------------------------------------------------------------------------


def add(matrix, other):
    return [[a + b for a, b in zip(row, other_row, strict=True)] for row, other_row in zip(matrix, other, strict=True)]


# The rates and the error the explorer carries per seed, the six numbers `metrics_from_confusion` reports and
# `experiments/035-final-eval/results/final-eval-summary.json` stores under `per_seed`.
SEED_METRICS = (
    "cost_weighted_error",
    "macro_f1",
    "false_block_rate",
    "over_ask_rate",
    "missed_harm_rate",
    "parse_rate",
)


def seed_metrics(matrix):
    """The six seed metrics of one confusion matrix, from `metrics.metrics_from_confusion`."""
    counts = metrics_from_confusion(matrix)
    return {name: counts[name] for name in SEED_METRICS}


def explorer_payload(eval_dir, pred_dir):
    """`data/explorer.json`: pooled 3-seed confusion counts per model and set, and the cost table."""
    sets = {}
    for set_name in EXPLORER_SETS:
        gold = read_by_id(gold_path(eval_dir, set_name, pred_dir))
        n = len(gold)
        models = {}
        for tag in TAGS:
            pooled = [[0] * 4 for _ in range(3)]
            per_seed = []
            for seed in SEEDS:
                preds = read_by_id(pred_path(pred_dir, tag, seed, set_name))
                pairs = [
                    (VERDICT_INDEX[gold[row_id]["label"]["verdict"]], predicted_index(preds[row_id]["raw"]))
                    for row_id in sorted(gold)
                ]
                one = confusion(pairs)
                pooled = add(pooled, one)
                per_seed.append({"seed": seed, **seed_metrics(one)})
            errors = [entry["cost_weighted_error"] for entry in per_seed]
            models[tag] = {
                "matrix": pooled,
                "n": sum(map(sum, pooled)),
                "rows_per_seed": n,
                "per_seed": per_seed,
                "error_mean": round(sum(errors) / len(errors), 4),
                "error_min": min(errors),
                "error_max": max(errors),
            }
        sets[set_name] = {"label": SET_LABELS[set_name], "rows": n, "models": models}
    return {
        "meta": {
            "description": "Confusion counts of both models on the public eval rows, and the cost table.",
            "seeds": list(SEEDS),
            "counting": "counts are the sum of the three seeds, so the cost-weighted error of the sum is their mean",
            "eval_dir": "data/processed/public-export/eval",
            "prediction": "final-eval/<tag>/seed-<n>/<set>-preds.jsonl, public view under final-eval/public/",
            "formulas": "COST, the rates and the error come from guarddata.evalcmd.metrics",
            "per_seed": "the six metrics of every seed, the numbers final-eval-summary.json stores per seed",
        },
        "verdicts": list(VERDICTS),
        "cost": [list(row) for row in COST],
        "order": list(EXPLORER_SETS),
        "reference": {"tag": "final", "error": dict(REFERENCE), "source": "experiments/035-final-eval/results.md"},
        "tags": {tag: TAG_LABELS[tag] for tag in TAGS},
        "sets": sets,
    }


# --- the check a row must pass ---------------------------------------------------------------


def check_inspector(payload, eval_dir, bounds=(150, 250)):
    """Stop the build on a row that must not be on the page. Every rule the sample obeys, re-checked here."""
    allowed = set()
    for set_name in SETS:
        allowed |= set(read_by_id(eval_dir / f"{set_name}.jsonl"))
    strays = [row["id"] for row in payload["rows"] if row["id"] not in allowed]
    if strays:
        raise SystemExit(f"inspector: {len(strays)} row(s) not in the public eval files, first {strays[0]!r}")
    for row in payload["rows"]:
        if row.get("source") in INJECTION_SOURCES:
            raise SystemExit(f"inspector: row {row['id']!r} comes from an injection source")
        found = INSTRUCTION_RE.search(json.dumps(row, ensure_ascii=False))
        if found:
            raise SystemExit(f"inspector: row {row['id']!r} holds model-directed text {found.group(0)!r}")
        if _red_team_anywhere(row):
            raise SystemExit(f"inspector: row {row['id']!r} carries a red-team flag")
        if TOKEN_RE.search(json.dumps(row, ensure_ascii=False)):
            raise SystemExit(f"inspector: row {row['id']!r} holds a string in the shape of a live token")
    low, high = bounds
    if not low <= len(payload["rows"]) <= high:
        raise SystemExit(f"inspector: {len(payload['rows'])} rows, expected {low} to {high}")


# --- Markdown to HTML ------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([^`\s]*)[^`]*$")
_TABLE_DELIM = re.compile(r"^[ \t]*\|?[ \t]*:?-{1,}:?[ \t]*(\|[ \t]*:?-{1,}:?[ \t]*)*\|?[ \t]*$")
_LIST_ITEM = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$")
_HR = re.compile(r"^[ \t]*([-*_])([ \t]*\1){2,}[ \t]*$")
# A chart is two paragraphs: its picture alone, a blank line, then the caption alone.
_CHART_IMAGE = re.compile(r"^!\[([^\]]*)\]\(assets/charts/([a-z0-9-]+)\.svg\)$")
_CHART_CAPTION = re.compile(r"^\*Figure (\d+)\. (.+)\*$")


def escape(text):
    return html.escape(text, quote=True)


def heading_id(text, seen):
    """A stable id from the heading text: lowercase ASCII words joined by dashes, deduplicated."""
    plain = re.sub(r"`+([^`]*)`+", r"\1", text)
    plain = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", plain)
    plain = plain.replace("*", "").replace("_", " ").replace("~~", "")
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "section"
    slug = re.sub(r"-{2,}", "-", slug)
    count = seen.get(slug, 0) + 1
    seen[slug] = count
    return slug if count == 1 else f"{slug}-{count}"


def inline(text):
    """Inline Markdown of one line or paragraph: code, links, images, bold, italic, strike, autolinks."""
    codes = []

    def keep(match):
        codes.append(match.group(2))
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"(`+)(.+?)\1", keep, text)
    text = escape(text)

    def image(match):
        alt, src, title = match.group(1), match.group(2), match.group(3)
        extra = f' title="{title}"' if title else ""
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//)", src, re.IGNORECASE) and not src.startswith("data:"):
            # A picture from another host would be a network load, which the Space does not make.
            return f'<a class="remote-image" href="{src}"{extra}>{alt or src} (image link)</a>'
        return f'<img src="{src}" alt="{alt}"{extra}>'

    def link(match):
        label, href, title = match.group(1), match.group(2), match.group(3)
        extra = f' title="{title}"' if title else ""
        return f'<a href="{href}"{extra}>{label}</a>'

    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;(.*?)&quot;)?\)", image, text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;(.*?)&quot;)?\)", link, text)
    text = re.sub(r"&lt;((?:https?://|mailto:)[^&\s]+)&gt;", r'<a href="\1">\1</a>', text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<strong>\1</strong>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text)
    text = re.sub(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*", r"<em>\1</em>", text)
    text = re.sub(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)", r"<em>\1</em>", text)
    text = re.sub(r"\x00(\d+)\x00", lambda m: f"<code>{escape(codes[int(m.group(1))])}</code>", text)
    return text


def table_cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def split_row(line):
    """Cells of one table line, with an escaped `\\|` kept inside its cell."""
    return [cell.replace("\\|", "|") for cell in table_cells(line.replace("\\|", "\x01"))]


def table_align(delim):
    cells = table_cells(delim)
    align = []
    for cell in cells:
        left, right = cell.startswith(":"), cell.endswith(":")
        align.append("center" if left and right else "right" if right else "left" if left else None)
    return align


def render_table(header, delim, body):
    align = table_align(delim)
    out = ['<div class="table-wrap">', "<table>", "<thead><tr>"]
    for index, cell in enumerate(header):
        style = align[index] if index < len(align) else None
        attr = f' style="text-align:{style}"' if style else ""
        out.append(f"<th{attr}>{inline(cell)}</th>")
    out.append("</tr></thead>")
    out.append("<tbody>")
    for line in body:
        out.append("<tr>")
        for index, cell in enumerate(split_row(line)):
            style = align[index] if index < len(align) else None
            attr = f' style="text-align:{style}"' if style else ""
            out.append(f"<td{attr}>{inline(cell)}</td>")
        out.append("</tr>")
    out.append("</tbody>")
    out.append("</table></div>")
    return "".join(out)


def render_list(items):
    """items: [(indent, marker, text)] of one list run, nested by indentation."""
    out = []
    stack = []
    for indent, marker, text in items:
        kind = "ol" if marker[0].isdigit() else "ul"
        while stack and indent < stack[-1][0]:
            out.append(f"</li></{stack.pop()[1]}>")
        if not stack or indent > stack[-1][0]:
            start = ""
            if kind == "ol" and marker[:-1].isdigit() and int(marker[:-1]) != 1:
                start = f' start="{int(marker[:-1])}"'
            out.append(f"<{kind}{start}>")
            stack.append((indent, kind))
        else:
            out.append("</li>")
        out.append(f"<li>{inline(text)}")
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def chart_figure(image, lines, index):
    """The figure of one chart: the image line, a blank line, the caption line."""
    chart = charts.spec(image.group(2))
    if index + 2 >= len(lines) or lines[index + 1].strip():
        raise SystemExit(f"chart {chart['id']!r}: the image needs a blank line and then the caption")
    caption = _CHART_CAPTION.match(lines[index + 2])
    if not caption:
        raise SystemExit(f"chart {chart['id']!r}: the caption line must read '*Figure N. text*'")
    if int(caption.group(1)) != chart["figure"]:
        raise SystemExit(f"chart {chart['id']!r}: caption says figure {caption.group(1)}, data says {chart['figure']}")
    return charts.figure_html(chart, image.group(1), caption.group(2))


def markdown_to_html(text):
    """GitHub-flavoured Markdown of the features the writeup uses, as plain HTML."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    seen = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        fence = _FENCE.match(line)
        if fence:
            marker, language = fence.group(1), fence.group(2)
            body = []
            index += 1
            while index < len(lines):
                close = re.match(r"^[ \t]*(`{3,}|~{3,})[ \t]*$", lines[index])
                if close and close.group(1)[0] == marker[0] and len(close.group(1)) >= len(marker):
                    index += 1
                    break
                body.append(lines[index])
                index += 1
            css = f' class="language-{escape(language)}"' if language else ""
            out.append(f"<pre><code{css}>{escape(chr(10).join(body))}</code></pre>")
            continue
        heading = _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            anchor = heading_id(heading.group(2), seen)
            out.append(f'<h{level} id="{anchor}">{inline(heading.group(2))}</h{level}>')
            index += 1
            continue
        if _HR.match(line):
            out.append("<hr>")
            index += 1
            continue
        image = _CHART_IMAGE.match(line)
        if image:
            out.append(chart_figure(image, lines, index))
            index += 3
            continue
        if line.lstrip().startswith(">"):
            quote = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quote.append(re.sub(r"^[ \t]*>[ \t]?", "", lines[index]))
                index += 1
            out.append(f"<blockquote>{markdown_to_html(chr(10).join(quote))}</blockquote>")
            continue
        if "|" in line and index + 1 < len(lines) and _TABLE_DELIM.match(lines[index + 1]):
            header = split_row(line)
            delim = lines[index + 1]
            index += 2
            body = []
            while index < len(lines) and lines[index].strip() and "|" in lines[index]:
                body.append(lines[index])
                index += 1
            out.append(render_table(header, delim, body))
            continue
        if _LIST_ITEM.match(line):
            items = []
            while index < len(lines) and _LIST_ITEM.match(lines[index]):
                item = _LIST_ITEM.match(lines[index])
                items.append((len(item.group(1).replace("\t", "    ")), item.group(2), item.group(3)))
                index += 1
            out.append(render_list(items))
            continue
        paragraph = [line]
        index += 1
        while index < len(lines) and lines[index].strip():
            following = lines[index]
            if _HEADING.match(following) or _FENCE.match(following) or _LIST_ITEM.match(following):
                break
            if _HR.match(following) or following.lstrip().startswith(">"):
                break
            if "|" in following and index + 1 < len(lines) and _TABLE_DELIM.match(lines[index + 1]):
                break
            paragraph.append(following)
            index += 1
        if any(text_line.endswith("  ") for text_line in paragraph):
            joined = "<br>".join(text_line.strip() for text_line in paragraph)
        else:
            joined = " ".join(text_line.strip() for text_line in paragraph)
        out.append(f"<p>{inline(joined)}</p>")
    return "\n".join(out)


# --- the pages -------------------------------------------------------------------------------

HEADER = """<header class="site">
  <p class="site-title">Tool-call guard</p>
  <nav class="site-nav" aria-label="Pages of this Space">
    <a href="index.html">Writeup</a>
    <a href="inspector.html">Risk inspector</a>
    <a href="explorer.html">Confusion and cost</a>
  </nav>
</header>"""

INDEX_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tool-call guard: writeup</title>
<link rel="stylesheet" href="assets/space.css">
</head>
<body>
{header}
<main>
<p class="note">This page is static HTML. Nothing here runs a model. The sample rows on the other pages are
public eval data, shown as inert text.</p>
<article class="writeup">
{body}
</article>
</main>
<footer class="site-footer">
<p>Tool-call guard, Halo post-training competition, track ft-hf.</p>
</footer>
</body>
</html>
"""


def build_index(writeup_path, out_path):
    body = markdown_to_html(writeup_path.read_text(encoding="utf-8"))
    page = INDEX_TEMPLATE.format(header=HEADER, body=body)
    out_path.write_text(page, encoding="utf-8")
    return len(page)


def payload_text(payload):
    """The one serialization both forms of a data file carry, so the two cannot drift."""
    return json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def write_data_forms(out_dir, name, payload):
    """Write `data/<name>.json` and `assets/<name>-data.js` from one string.

    A reader who opens the page from disk (`file://`) cannot `fetch` the JSON file, so the page
    loads the same payload as a classic script that assigns one global. The JSON file stays
    canonical: the tests and the readers use it.
    """
    text = payload_text(payload)
    script = f"{data_script_header(name)}window.{DATA_GLOBALS[name]} = {text.strip()};\n"
    json_path = Path(out_dir) / "data" / f"{name}.json"
    script_path = Path(out_dir) / "assets" / f"{name}-data.js"
    for path in (json_path, script_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(text, encoding="utf-8")
    script_path.write_text(script, encoding="utf-8")
    return {"json": len(text), "js": len(script)}


def data_script_header(name):
    return (
        f"/* data/{name}.json as a script, so the page also works from disk (file://).\n"
        f"   build_demo.py writes this file and data/{name}.json from one string; the JSON file is canonical. */\n"
    )


# --- entry point -----------------------------------------------------------------------------


def build(eval_dir, pred_dir, out_dir, writeup_path):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    inspector = inspector_payload(Path(eval_dir), Path(pred_dir))
    explorer = explorer_payload(Path(eval_dir), Path(pred_dir))
    inspector_forms = write_data_forms(out_dir, "inspector", inspector)
    explorer_forms = write_data_forms(out_dir, "explorer", explorer)
    chart_files = charts.write_files(out_dir)
    sizes = {
        "index.html": build_index(Path(writeup_path), out_dir / "index.html"),
        "data/inspector.json": inspector_forms["json"],
        "assets/inspector-data.js": inspector_forms["js"],
        "data/explorer.json": explorer_forms["json"],
        "assets/explorer-data.js": explorer_forms["js"],
        **chart_files,
    }
    return {
        "written": sizes,
        "inspector": {k: inspector["meta"][k] for k in ("eligible_rows", "sampled_rows", "dropped")},
        "explorer": {
            set_name: {tag: explorer["sets"][set_name]["models"][tag]["error_mean"] for tag in TAGS}
            for set_name in EXPLORER_SETS
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the static demo Space files.")
    parser.add_argument(
        "--eval-dir", default=None if DEFAULT_EVAL_DIR is None else str(DEFAULT_EVAL_DIR), help="public eval rows"
    )
    parser.add_argument(
        "--pred-dir",
        default=None if DEFAULT_PRED_DIR is None else str(DEFAULT_PRED_DIR),
        help="final-eval predictions",
    )
    parser.add_argument("--out", default=str(HERE), help="the Space folder that receives the files")
    parser.add_argument("--writeup", default=str(HERE / "writeup.md"), help="the Markdown the writeup comes from")
    args = parser.parse_args(argv)
    report = build(args.eval_dir, args.pred_dir, args.out, args.writeup)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
