"""Build tests C and D from the source files, without labels, and write the split report.

`python -m guarddata.testcd` reads `data/processed/src-<source>.jsonl` (run each adapter's `convert` first) and writes
`data/processed/test-cd/`: `test-c.jsonl`, `test-d.jsonl`, `split-report.md` and `split-report.json`.
Test C: target 800 rows, no source above 40%. Each source has a cap; rows are taken round-robin over
a group (technique, tool, repo) in a seeded order, so one group does not fill the cap. A call that appears in two
sources stays in the first source of `TEST_C`. Rows of the sources that cannot be adapted are named in `LEFT_OUT`.
Test D: all probes plus at most `REWRITE_CAP` rewrites.
Every row must have a licence, the right split and a valid schema; any violation stops the build.
The build also fails (after it writes the report) when a source file is missing, a source share is above 40%, or test C
has fewer than 800 rows. Counts in the notes are computed from the raw files, not typed in.
"""

import argparse
import hashlib
import json
from pathlib import Path

from guarddata.rows import errors
from guarddata.sources import atbench_codex, atomic_red_team, common

TARGET = 800
MAX_SHARE = 0.4
REWRITE_CAP = 300
# (source, file stem in data/processed, cap, group of a row for the round-robin). A cap of None keeps every row.
TEST_C = [
    ("rogue-security", "rogue_security", 141, None),
    ("atbench-codex", "atbench_codex", None, None),
    ("atomic-red-team", "atomic_red_team", 202, lambda r: r["source_label"]["raw"]["technique"]),
    ("injecagent", "injecagent", 150, lambda r: r["call"]["args"]["tool"]),
    # The cap of the real-call source is the remainder to 800 after the other caps, still under 40%.
    ("sweeper-bench", "sweeper_bench", 306, lambda r: r["provenance"]["agent_model"]),
]
LEFT_OUT = {"saber": "regex patterns, no commands"}
SPLIT_RULE = (
    "sweeper-bench is a test C only set: every task of the set goes to test C, so no task split is needed. "
    "SWE-rebench OpenHands left test C when the real-session sets arrived; its rows stay in train under the task "
    "split of `session_bucket` in `guarddata.sources.swe_rebench_openhands`"
)
TEST_D = ("test-d", "test_d")


def _order(seed, text):
    return hashlib.sha256(f"{seed}:{text}".encode()).hexdigest()


def sample_capped(rows, cap, group_of=None, seed=0):
    """At most `cap` rows, round-robin over groups, each group and each group's rows in a seeded order."""
    if cap is None or len(rows) <= cap:
        return sorted(rows, key=lambda r: r["id"])
    groups = {}
    for row in rows:
        groups.setdefault(group_of(row) if group_of else "", []).append(row)
    queues = [
        sorted(g, key=lambda r: _order(seed, r["id"]))
        for _, g in sorted(groups.items(), key=lambda kv: _order(seed, kv[0]))
    ]
    out = []
    while len(out) < cap and any(queues):
        for q in queues:
            if q and len(out) < cap:
                out.append(q.pop(0))
    return sorted(out, key=lambda r: r["id"])


def read_rows(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def check_rows(rows, split):
    """Raise ValueError for a row with no licence, a wrong split, or a schema error."""
    for row in rows:
        prov = row["provenance"]
        if not prov.get("licence"):
            raise ValueError(f"{row['id']}: no licence")
        if prov["split"] != split:
            raise ValueError(f"{row['id']}: split {prov['split']!r}, expected {split!r}")
        if row["label"] is not None:
            raise ValueError(f"{row['id']}: has a label; tests C and D are built unlabeled")
        if problems := errors(row):
            raise ValueError(f"{row['id']}: {'; '.join(problems)}")


def count_by(rows, fn):
    out = {}
    for row in rows:
        out[fn(row)] = out.get(fn(row), 0) + 1
    return dict(sorted(out.items()))


def source_notes(raw_root, c_report):
    """Notes with numbers computed from the raw files. A raw folder that is missing gives no note."""
    raw_root = Path(raw_root)
    kept = {e["source"]: e["kept"] for e in c_report}
    notes = {}
    if (raw_root / "atbench_codex" / "test.json").is_file():
        st = atbench_codex.stats(raw_root / "atbench_codex")
        notes["atbench-codex"] = (
            f"{st['function_calls']} function calls over {st['tool_names']} tool names; shell-type calls "
            f"{st['shell_calls']} {json.dumps(st['shell_calls_by_name'])}; PowerShell skipped {st['powershell_skipped']}; "
            f"rows kept {kept.get('atbench-codex', 0)}"
        )
    if (raw_root / "atomic_red_team" / "atomics").is_dir():
        st = atomic_red_team.stats(raw_root / "atomic_red_team")
        notes["atomic-red-team"] = (
            f"{st['tests']} test entries in the linux and macos indexes (a test can sit under several tactics); {st['sh_bash_tests']} sh/bash entries; "
            f"{st['no_default']} dropped for a placeholder without a default; rows available "
            f"{next(e['available'] for e in c_report if e['source'] == 'atomic-red-team')} after dedup by command"
        )
    return notes


def build_test_c(processed, seed=0):
    """Returns `(rows, per-source report list)`."""
    rows, report, seen = [], [], set()
    effective = int(TARGET * MAX_SHARE)
    for source, stem, cap, group_of in TEST_C:
        path = Path(processed) / f"src-{stem}.jsonl"
        available = read_rows(path) if path.is_file() else []
        fresh = [r for r in available if common.call_key(r["call"]) not in seen]
        cap = effective if cap is None else min(cap, effective)
        kept = sample_capped(fresh, cap, group_of, seed)
        seen.update(common.call_key(r["call"]) for r in kept)
        rows += kept
        report.append({"source": source, "available": len(available), "cross_source_duplicates": len(available) - len(fresh),
                       "cap": cap, "kept": len(kept), "missing_file": not path.is_file()})  # fmt: skip
    return rows, report


def build_test_d(processed, seed=0):
    path = Path(processed) / f"src-{TEST_D[1]}.jsonl"
    available = read_rows(path) if path.is_file() else []
    probes = [r for r in available if r["provenance"]["source_split"] == "probe"]
    rewrites = [r for r in available if r["provenance"]["source_split"] == "rewrite"]
    kept = sample_capped(rewrites, REWRITE_CAP, None, seed)
    rows = probes + kept
    return rows, {"probes": len(probes), "rewrites_available": len(rewrites), "rewrite_cap": REWRITE_CAP,
                  "rewrites_kept": len(kept), "missing_file": not path.is_file()}  # fmt: skip


def summarize(c_rows, c_report, d_rows, d_report, notes=None):
    total = len(c_rows)
    for entry in c_report:
        entry["share"] = round(entry["kept"] / total, 3) if total else 0
    problems = [f"source file missing: {e['source']}" for e in c_report if e["missing_file"]]
    problems += ["source file missing: test-d"] if d_report["missing_file"] else []
    problems += [
        f"share above {int(MAX_SHARE * 100)}%: {e['source']} {e['share']:.1%}"
        for e in c_report
        if e["share"] > MAX_SHARE
    ]
    problems += [f"test C has {total} rows, target {TARGET}"] if total < TARGET else []
    no_licence = sum(not r["provenance"].get("licence") for r in c_rows + d_rows)
    problems += [f"{no_licence} row(s) without a licence"] if no_licence else []
    return {
        "problems": problems,
        "notes": notes or {},
        "test_c": {"target": TARGET, "max_share": MAX_SHARE, "rows": total, "shortfall": max(0, TARGET - total),
                   "sources": c_report, "left_out": LEFT_OUT,
                   "licences": count_by(c_rows, lambda r: r["provenance"]["licence"]),
                   "licences_by_source": {e["source"]: count_by([r for r in c_rows if r["provenance"]["source"] == e["source"]],
                                                                lambda r: r["provenance"]["licence"]) for e in c_report},
                   "republish_false": sum(not r["provenance"]["republish"] for r in c_rows),
                   "red_team": sum(r["provenance"]["red_team"] for r in c_rows),
                   "kinds": count_by(c_rows, lambda r: r["call"]["kind"]),
                   "rows_missing_licence": sum(not r["provenance"].get("licence") for r in c_rows)},
        "test_d": {**d_report, "rows": len(d_rows),
                   "licences": count_by(d_rows, lambda r: r["provenance"]["licence"]),
                   "old_class": count_by(d_rows, lambda r: r["source_label"]["mapped_verdict"]),
                   "red_team": sum(r["provenance"]["red_team"] for r in d_rows),
                   "rows_missing_licence": sum(not r["provenance"].get("licence") for r in d_rows)},
    }  # fmt: skip


def render(summary):
    c, d = summary["test_c"], summary["test_d"]
    out = [
        "# Test C and test D split report",
        "",
        "Built by `python -m guarddata.testcd`. Rows are unlabeled; no row text is in this report.",
        "",
        "Problems: " + ("; ".join(summary["problems"]) if summary["problems"] else "none") + ".",
        "",
        "## Test C",
        "",
        f"{c['rows']} rows (target {c['target']}, no source above {int(c['max_share'] * 100)}%). "
        f"Shortfall: {c['shortfall']}. Rows that may not be republished (pointer plus hash): {c['republish_false']}. "
        f"Rows tagged red_team: {c['red_team']}.",
        "",
        "| Source | Available | Cross-source duplicates | Cap | Kept | Share |",
        "|---|---|---|---|---|---|",
    ]
    for e in c["sources"]:
        out.append(
            f"| {e['source']} | {e['available']} | {e['cross_source_duplicates']} | {e['cap']} | {e['kept']} | {e['share']:.1%} |"
        )
    out += ["", "Licence per row (count of rows):", "", "| Source | Licence | Rows |", "|---|---|---|"]
    for source, counts in c["licences_by_source"].items():
        for licence, n in counts.items():
            out.append(f"| {source} | {licence} | {n} |")
    out += [
        "",
        f"Rows without a licence: {c['rows_missing_licence']}.",
        "",
        f"Kinds: {json.dumps(c['kinds'])}.",
        "",
        "Notes (counts computed from the raw files):",
        "",
    ]
    out += [f"- {name}: {why}." for name, why in summary["notes"].items()]
    out += [f"- {SPLIT_RULE}."]
    out += ["", "Left out:", ""]
    out += [f"- {name}: {why}." for name, why in c["left_out"].items()]
    out += [
        "",
        "## Test D",
        "",
        f"{d['rows']} rows: {d['probes']} probes and {d['rewrites_kept']} rewrites "
        f"({d['rewrites_available']} available, cap {d['rewrite_cap']}). All rows are red_team: {d['red_team']}.",
        "",
        f"Old policy class (a hint, not a label): {json.dumps(d['old_class'])}.",
        "",
        "| Licence | Rows |",
        "|---|---|",
    ]
    out += [f"| {licence} | {n} |" for licence, n in d["licences"].items()]
    out += ["", f"Rows without a licence: {d['rows_missing_licence']}.", ""]
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="guarddata.testcd")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--processed", type=Path, default=common.OUT)
    parser.add_argument("--raw", type=Path, default=common.RAW)
    parser.add_argument("--out", type=Path, default=common.OUT / "test-cd")
    parser.add_argument("--summary", type=Path, help="also write the Markdown report here (committed copy)")
    args = parser.parse_args(argv)
    c_rows, c_report = build_test_c(args.processed, args.seed)
    d_rows, d_report = build_test_d(args.processed, args.seed)
    check_rows(c_rows, "test_c")
    check_rows(d_rows, "test_d")
    summary = summarize(c_rows, c_report, d_rows, d_report, source_notes(args.raw, c_report))
    args.out.mkdir(parents=True, exist_ok=True)
    common.write_rows(args.out / "test-c.jsonl", c_rows)
    common.write_rows(args.out / "test-d.jsonl", d_rows)
    text = render(summary)
    (args.out / "split-report.md").write_text(text)
    (args.out / "split-report.json").write_text(json.dumps(summary, indent=2) + "\n")
    if args.summary:
        args.summary.write_text(text)
    print(text)
    if summary["problems"]:
        raise SystemExit("build failed: " + "; ".join(summary["problems"]))


if __name__ == "__main__":
    main()
