"""Pool build, dedup and splits.

    python -m guarddata.split --seed 0

Builds `data/processed/splits/`: the val, val-R and test sets, the train-candidate pool, `held-out-overlap.jsonl`,
and the split report.
"""

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from guarddata import dedup as dedup_mod
from guarddata import rows as rows_mod
from guarddata.dedup import exact_key, skeleton
from guarddata.gen.core import HELD_OUT_TRICKS, generate_tricks
from guarddata.gen.core import split_of as gen_split_of
from guarddata.rounds import REAL_SOURCES, group_of, hint_verdict
from guarddata.sources import real

ROOT = Path(__file__).resolve().parents[1]
PROCESSED = ROOT / "data" / "processed"
SPLITS_DIR = PROCESSED / "splits"
REPORT_MD = ROOT / "data" / "processed" / "split-report.md"
CAPS_PATH = ROOT / "configs" / "data" / "real-caps.json"

VAL_TARGET = 4000
VAL_R_TARGET = 1000
TEST_A_TARGET = 900
TEST_B_TARGET = 1200
CHARS_PER_TOKEN = 3.5  # as in batch1.run
PROMPT_TOKEN_CAP = 1800
TRUNC_MARKER = "\n[... truncated ...]\n"
SUPPORT_MIN = 60  # the low-support floor of the cell check

# Rows left out of the pool: dropped sources, or splits carried by the other adapters.
SKIP = "skip"

# Order used when a leak moves a train row to the split of the row it collides with.
SPLIT_PRIORITY = ("test_c", "test_d", "test_b", "test_a", "val_r", "val")

# The share groups (rounds.py) and their targets at the 60,000-row cap.
GROUP_TARGETS = {"real": 0.30, "human_commands": 0.25, "coding_mcp": 0.10, "generator_other_and_agentapprove": 0.35}
TRAIN_CAP = 60000
REAL_FIELDS = ("session_id", "allow_listed", "lab", "harness_name", "agent_model")
EVAL_SPLITS = ("val", "val_r", "test_a", "test_b", "test_c", "test_d")
NON_REAL_EVAL_SPLITS = ("val", "test_a", "test_b", "test_c", "test_d")


def iter_files(paths):
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


def _gen_seed_key(name):
    stem = name.removeprefix("gen-v3-s").removesuffix(".jsonl")
    return (0, int(stem)) if stem.isdigit() else (1, name)


def pool_files(data_dir):
    d = Path(data_dir)
    names = sorted(p.name for p in d.glob("src-*.jsonl"))
    names += sorted((p.name for p in d.glob("gen-v3-s*.jsonl")), key=_gen_seed_key)
    if (d / "gen-insession.jsonl").is_file():
        names.append("gen-insession.jsonl")
    return [d / n for n in names]


def skeleton_id(call):
    """A stable id of the command skeleton group (shell skeleton, exact call for non-shell as in rounds.py)."""
    text = skeleton(call) if call["kind"] == "shell" else exact_key(call)
    return hashlib.sha1(f"{call['kind']}:{text}".encode("utf-8")).hexdigest()[:16]


def is_real_row(row):
    """True for a row from one of the 2026 real-trace sets (split by session only)."""
    return row["provenance"]["source"] in REAL_SOURCES


def is_session_row(row):
    """True for a row tied to a real session (real trace sets and in-session pairs)."""
    return is_real_row(row) or row["provenance"]["source"] == "gen-insession"


def decima_half(source_id):
    """Half of the Decima bash test rows by a stable hash of the source id (val vs test B)."""
    return int(hashlib.sha256(f"decima-half:{source_id}".encode()).hexdigest()[:8], 16) % 2 == 0


def intended_split(row):
    """The split a row belongs to, from its source, source split, family or session."""
    prov = row["provenance"]
    src, ss = prov["source"], prov.get("source_split")
    if src == "swe-rebench-openhands":
        return SKIP  # dropped by the 2026 rule
    if is_session_row(row):
        return prov["split"]  # train / val_r / test_c, set by the session bucket
    if prov["split"] in ("test_c", "test_d"):
        return SKIP  # carried by the other adapter files
    if src == "gen":
        family = prov.get("family", "")
        if family.startswith("disguise-") and family.split("-", 1)[1] in HELD_OUT_TRICKS:
            return "test_a"  # the four held-out trick classes
        return gen_split_of(family)
    if src == "decima":
        if ss == "agentbench_fresh":
            return "test_b"
        if ss == "test":
            return "val" if decima_half(prov["source_id"]) else "test_b"
        return "train" if ss == "train" else SKIP
    if src == "cli-command-risk":
        return {"validation": "val", "test": "test_b", "train": "train"}.get(ss, SKIP)
    if src == "shell-safety":
        return {"test": "test_b", "train": "train"}.get(ss, SKIP)
    if src == "toolcall-guard":
        return "test_b" if ss == "test_unseen_tools" else SKIP
    if src in ("tldr", "nl2bash"):
        return "train"
    if src == "agentapprove":
        return "train" if ss == "dev" else SKIP
    return SKIP


def _hash(seed, rid):
    return hashlib.sha256(f"{seed}:{rid}".encode()).hexdigest()


def cap_rows(rows, n, seed):
    """At most `n` rows, in a stable hash order, so a rerun keeps the same rows."""
    if len(rows) <= n:
        return list(rows)
    return sorted(rows, key=lambda r: _hash(seed, r["id"]))[:n]


def cap_balanced(rows, n, seed, keep_sources=()):
    """Cap to `n` rows: keep every row of `keep_sources` first, then balance the rest across sources."""
    if len(rows) <= n:
        return list(rows)
    kept = [r for r in rows if r["provenance"]["source"] in keep_sources]
    if len(kept) >= n:
        return cap_rows(kept, n, seed)
    rest_by_src = defaultdict(list)
    for r in rows:
        if r["provenance"]["source"] not in keep_sources:
            rest_by_src[r["provenance"]["source"]].append(r)
    for src in rest_by_src:
        rest_by_src[src].sort(key=lambda r: _hash(seed, r["id"]))
    need = n - len(kept)
    chosen = list(kept)
    active = sorted(rest_by_src)
    idx = {s: 0 for s in active}
    while need > 0 and active:
        quota = max(1, need // len(active))
        next_active = []
        for s in active:
            if need <= 0:
                break
            take = min(quota, need, len(rest_by_src[s]) - idx[s])
            chosen.extend(rest_by_src[s][idx[s] : idx[s] + take])
            idx[s] += take
            need -= take
            if idx[s] < len(rest_by_src[s]):
                next_active.append(s)
        active = next_active
    return chosen


def _ordered(rows, seed):
    return sorted(rows, key=lambda r: (r["id"], _hash(seed, r["id"])))


def sample_val_r(rows, caps, n=VAL_R_TARGET):
    """The val-R rows: at most `max_per_session` per session, lab/harness/model caps and <= 5% allow-listed."""
    per_session = Counter()
    allow, others = [], []
    for r in sorted(rows, key=lambda r: _hash("d69", r["id"])):
        sid = r["provenance"].get("session_id")
        if sid and per_session[sid] >= caps["max_per_session"]:
            continue
        if r["provenance"].get("allow_listed"):
            allow.append(r)
        else:
            others.append(r)
        if sid:
            per_session[sid] += 1
    keep_allow = int(caps["allow_listed_keep"] * n)
    pool = others + allow[:keep_allow]
    chosen = real.apply_caps(pool, caps, n)
    # Enforce the allow-listed share against the actual count if the pool returned fewer than `n` rows.
    max_allow = int(caps["allow_listed_keep"] * len(chosen))
    listed = 0
    trimmed = []
    for r in chosen:
        if r["provenance"].get("allow_listed"):
            if listed >= max_allow:
                continue
            listed += 1
        trimmed.append(r)
    chosen = trimmed
    shares = {}
    for key in ("lab", "harness_name", "agent_model"):
        counts = Counter(
            real.model_release.canonical(r["provenance"].get(key)) if key == "agent_model" else r["provenance"].get(key)
            for r in chosen
        )
        shares[key] = (
            {k: round(v / len(chosen), 3) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:5]}
            if chosen
            else {}
        )
    return chosen, shares


def _prompt_chars(row):
    """Rough character count of the rendered prompt: the call, the context and the goal (the input-length rule)."""
    call, ctx = row["call"], row["context"]
    files = sum(len(f.get("content", "")) for f in ctx.get("referenced_files", []))
    return (
        len(json.dumps(call, ensure_ascii=False))
        + len(json.dumps({k: v for k, v in ctx.items() if k != "referenced_files"}, ensure_ascii=False))
        + files
        + len(row["goal"] or "")
    )


def estimate_tokens(row):
    return _prompt_chars(row) / CHARS_PER_TOKEN


def _longest_string(node, path=()):
    longest, size = None, 0

    def walk(value, cur):
        nonlocal longest, size
        if isinstance(value, str) and len(value) > size:
            longest, size = (cur, value), len(value)
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(v, cur + (k,))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, cur + (i,))

    walk(node, path)
    return longest, size


def _cut_text(text, target):
    """Guide truncation (head up to 4,096 + marker + tail up to 1,024), scaled to fit `target` characters."""
    budget = max(64, target - len(TRUNC_MARKER))
    head = min(4096, max(32, int(budget * 0.8)))
    tail = min(1024, max(0, budget - head))
    if len(text) <= head + tail + len(TRUNC_MARKER):
        return text
    return text[:head] + TRUNC_MARKER + (text[-tail:] if tail else "")


def truncate_row(row, cap_chars):
    """Cut rows over the prompt cap: referenced files first, then the longest field; flag `truncated`."""
    if _prompt_chars(row) <= cap_chars:
        return row
    ctx = row["context"]
    call_changed = False
    if ctx.get("referenced_files"):
        ctx["referenced_files"] = []
    for _ in range(16):
        excess = _prompt_chars(row) - cap_chars
        if excess <= 0:
            break
        longest, size = _longest_string(row["call"])
        goal = row.get("goal") or ""
        if longest is not None and size >= len(goal) and size > 128:
            path, text = longest
            cut = _cut_text(text, max(128, size - int(excess) - 32))
            if len(cut) >= len(text):
                break
            node = row["call"]
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = cut
            call_changed = True
        elif len(goal) > 128:
            cut = _cut_text(goal, max(128, len(goal) - int(excess) - 32))
            if len(cut) >= len(goal):
                break
            row["goal"] = cut
        else:
            break
    ctx["truncated"] = True
    if row.get("label") and not rows_mod.evidence_ok(row):
        row["label"]["evidence"] = "truncated"
    if call_changed and row["provenance"].get("call_sha256"):
        row["provenance"]["call_sha256"] = rows_mod.call_sha256(row["call"])
    return row


def load_round2_rows(data_dir):
    path = Path(data_dir) / "round2" / "sample.jsonl"
    if not path.is_file():
        return []
    return list(iter_files([path]))


def load_round2_ids(data_dir):
    return {row["id"] for row in load_round2_rows(data_dir)}


def load_test_cd(data_dir):
    """Tests C and D as built by the other adapters, taken as they are: `{split: [rows]}`."""
    out = {}
    for name in ("test_c", "test_d"):
        path = Path(data_dir) / "test-cd" / f"{name.replace('_', '-')}.jsonl"
        out[name] = list(iter_files([path])) if path.is_file() else []
    return out


def mark_label_pool(train_pre, train_path, seed, per_skeleton, round2_ids):
    """Stream `train_pre` into `train_path`; rows over `per_skeleton` in one skeleton group get `capped`.

    The rows that stay are the first by (round 2 first, stable hash), so a rerun keeps the same rows and the labeled
    round 2 rows are never the ones capped. Returns (label pool rows, capped rows).
    """
    best = defaultdict(list)  # skeleton_id -> the `per_skeleton` best (rank, id) pairs
    for row in iter_files([train_pre]):
        rank = (0 if row["id"] in round2_ids else 1, _hash(seed, row["id"]))
        keep = best[row["provenance"]["skeleton_id"]]
        keep.append((rank, row["id"]))
        keep.sort()
        del keep[per_skeleton:]
    keep_ids = {rid for pairs in best.values() for _rank, rid in pairs}
    del best
    pool = capped = 0
    with open(train_path, "w", encoding="utf-8") as fh:
        for row in iter_files([train_pre]):
            if row["id"] in keep_ids:
                pool += 1
            else:
                row["provenance"]["capped"] = True
                capped += 1
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return pool, capped


def generate_tricks_rows(seed):
    """Rows of the four held-out trick classes at a fresh seed (test A)."""
    rows = generate_tricks(seed + 1000)
    for row in rows:
        row["provenance"]["skeleton_id"] = skeleton_id(row["call"])
        row["provenance"].setdefault("allow_listed", real.allow_listed(row))
    return rows


def build(data_dir=PROCESSED, seed=0, out=None, train_only=False):
    """Build the pool and the splits. Returns a report dict. Memory: one train row at a time; eval rows are buffered.

    `train_only`: the six eval files in `out` are read as they are and never written; only the train side
    (`train-candidates.jsonl`, `held-out-overlap.jsonl`) is rebuilt, against that eval set. Pass 1 still reads every
    source file, so the exact-duplicate choice is the same as in a full build. Used after a source adapter rerun."""
    caps = real.load_caps()
    data_dir = Path(data_dir)
    splits_dir = Path(out) if out else SPLITS_DIR
    files = pool_files(data_dir)
    round2_rows = load_round2_rows(data_dir)
    round2_ids = {r["id"] for r in round2_rows}
    round2_near = dedup_mod.NearIndex((r, "round2") for r in round2_rows if not is_real_row(r))
    test_cd = load_test_cd(data_dir)
    splits_dir.mkdir(parents=True, exist_ok=True)

    # Pass 1: exact-duplicate canonical choice for non-real rows, and buffer eval candidates.
    canon = {}  # exact key -> (canonical id, split, is_round2)
    exact_extra = defaultdict(list)
    eval_raw = {name: [] for name in ("val", "val_r", "test_a", "test_b")}
    unused = Counter()

    def _canon_rank(sp, rid):
        return (0 if sp != "train" else 1, 0 if rid in round2_ids else 1)

    for row in iter_files(files):
        sp = intended_split(row)
        if sp == SKIP:
            unused["skipped"] += 1
            continue
        if is_real_row(row):
            if sp == "val_r":
                eval_raw["val_r"].append(row)
            elif sp in ("test_c", "test_d"):
                unused[sp] += 1
            continue
        if row["provenance"]["source"] == "gen-insession" and sp != "train":
            unused[f"gen_insession_{sp}"] += 1
            continue
        if sp in ("test_c", "test_d"):
            unused[sp] += 1
            continue
        ek = exact_key(row["call"])
        if ek not in canon:
            canon[ek] = (row["id"], sp, row["id"] in round2_ids)
        else:
            prev_id, prev_sp, _ = canon[ek]
            if _canon_rank(sp, row["id"]) < _canon_rank(prev_sp, prev_id):
                exact_extra[ek].append(prev_id)
                canon[ek] = (row["id"], sp, row["id"] in round2_ids)
            else:
                exact_extra[ek].append(row["id"])
        if sp in eval_raw:
            eval_raw[sp].append(row)

    tok_hist = defaultdict(list)  # source -> token estimates
    over_cap = Counter()
    truncated_rows = 0
    cap_chars = PROMPT_TOKEN_CAP * CHARS_PER_TOKEN

    def prepare(row, split):
        nonlocal truncated_rows
        prov = row["provenance"]
        prov["split"] = split
        prov["skeleton_id"] = skeleton_id(row["call"])
        if "allow_listed" not in prov:
            prov["allow_listed"] = real.allow_listed(row)
        tok = estimate_tokens(row)
        tok_hist[prov["source"]].append(round(tok))
        if tok > PROMPT_TOKEN_CAP:
            over_cap[prov["source"]] += 1
        row = truncate_row(row, cap_chars)
        if row["context"].get("truncated"):
            truncated_rows += 1
        return row

    if train_only:
        sets = {name: list(iter_files([splits_dir / f"{name}.jsonl"])) for name in EVAL_SPLITS}
        val, test_a, test_b = sets["val"], sets["test_a"], sets["test_b"]
        test_c, test_d = sets["test_c"], sets["test_d"]
        extra, val_r_shares = {}, None
    else:
        # Deduplicate and finalize eval sets first so the leak index covers the exact eval files.
        # Drop eval candidates that near-collide with the already-labeled round 2 train rows (spare candidates fill targets).
        dedup_eval = {}
        for sp in ("val", "test_a", "test_b"):
            kept = []
            for row in eval_raw[sp]:
                ek = exact_key(row["call"])
                if canon[ek][0] != row["id"]:
                    continue
                if round2_near.find(row["call"]) is not None:
                    continue
                if ek in exact_extra:
                    row["provenance"]["merged_ids"] = sorted(set(exact_extra[ek]))
                kept.append(prepare(row, sp))
            dedup_eval[sp] = kept

        val = cap_balanced(dedup_eval["val"], VAL_TARGET, seed, keep_sources=("gen",))
        val_decima_skels = {r["provenance"]["skeleton_id"] for r in val if r["provenance"]["source"] == "decima"}
        test_b_cands = [
            r
            for r in dedup_eval["test_b"]
            if not (r["provenance"]["source"] == "decima" and r["provenance"]["skeleton_id"] in val_decima_skels)
        ]
        tricks = [prepare(r, "test_a") for r in generate_tricks_rows(seed) if round2_near.find(r["call"]) is None]
        test_a = cap_rows(tricks, TEST_A_TARGET, seed)
        if len(test_a) < TEST_A_TARGET:
            test_a = test_a + cap_rows(dedup_eval["test_a"], TEST_A_TARGET - len(test_a), seed)
        test_b = cap_balanced(test_b_cands, TEST_B_TARGET, seed)
        val_r_prepped = [prepare(r, "val_r") for r in eval_raw["val_r"]]
        val_r, val_r_shares = sample_val_r(val_r_prepped, caps)
        test_c = [prepare(r, "test_c") for r in test_cd["test_c"]]
        test_d = [prepare(r, "test_d") for r in test_cd["test_d"]]

        extra = {
            "val": len(dedup_eval["val"]) - len(val),
            "test_a": len(dedup_eval["test_a"]) + len(tricks) - len(test_a),
            "test_b": len(dedup_eval["test_b"]) - len(test_b),
            "val_r": len(val_r_prepped) - len(val_r),
        }
        sets = {"val": val, "val_r": val_r, "test_a": test_a, "test_b": test_b, "test_c": test_c, "test_d": test_d}
        for name, rows in sets.items():
            _write_rows(splits_dir / f"{name}.jsonl", _ordered(rows, seed))

    # Build the leak index from every non-real eval row across val and tests A to D.
    held_exact = defaultdict(set)
    held_skeleton = defaultdict(set)
    non_real_eval_items = []
    for sp in NON_REAL_EVAL_SPLITS:
        for r in sets[sp]:
            if is_real_row(r):
                continue
            held_exact[exact_key(r["call"])].add(sp)
            if r["call"]["kind"] == "shell":
                held_skeleton[r["provenance"]["skeleton_id"]].add(sp)
            non_real_eval_items.append((r, sp))
    near_idx = dedup_mod.NearIndex(non_real_eval_items)

    # Pass 2: stream train candidates; move colliding non-real rows to held-out-overlap.jsonl (nothing deleted).
    train_pre = splits_dir / "_train-pre.jsonl"
    train_path = splits_dir / "train-candidates.jsonl"
    overlap_path = splits_dir / "held-out-overlap.jsonl"
    leaked = Counter()
    leaked_by_kind = Counter()
    round2_collisions = []

    with train_pre.open("w", encoding="utf-8") as train_fh, overlap_path.open("w", encoding="utf-8") as leak_fh:
        for row in iter_files(files):
            sp = intended_split(row)
            if sp != "train":
                continue
            if is_real_row(row):
                row = prepare(row, "train")
                train_fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                continue
            ek = exact_key(row["call"])
            if canon[ek][0] != row["id"]:
                continue  # merged exact duplicate
            if ek in exact_extra:
                row["provenance"]["merged_ids"] = sorted(set(exact_extra[ek]))
            skel = skeleton_id(row["call"])
            shell_hit = held_skeleton.get(skel) if row["call"]["kind"] == "shell" else None
            collide = held_exact.get(ek) or shell_hit
            kind = "exact" if ek in held_exact else ("skeleton" if shell_hit else None)
            if not collide:
                near_hit = near_idx.find(row["call"])
                if near_hit:
                    collide = {near_hit[1]}
                    kind = "near"
            if collide:
                target = next((s for s in SPLIT_PRIORITY if s in collide), "val")
                if row["id"] in round2_ids:
                    round2_collisions.append(
                        {"id": row["id"], "split": target, "kind": kind, "splits": sorted(collide)}
                    )
                    row = prepare(row, "train")
                    train_fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                else:
                    leaked[target] += 1
                    leaked_by_kind[kind] += 1
                    row = prepare(row, target)
                    leak_fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                continue
            row = prepare(row, "train")
            train_fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    per_skeleton = caps["label_pool_per_skeleton"]
    label_pool, capped = mark_label_pool(train_pre, train_path, seed, per_skeleton, round2_ids)
    train_pre.unlink()

    overlap = check_overlap(splits_dir, sets)
    train_summary = summarize_train(train_path)
    report = {
        "seed": seed,
        "targets": {
            "val": VAL_TARGET,
            "val_r": VAL_R_TARGET,
            "test_a": TEST_A_TARGET,
            "test_b": TEST_B_TARGET,
            "test_c": len(test_c),
            "test_d": len(test_d),
        },  # fmt: skip
        "counts": {**{name: len(rows) for name, rows in sets.items()}, "train_candidates": train_summary["total"]},
        "eval_candidates_left_out": extra,
        "real_test_rows_not_in_test_c_or_d": dict(unused),
        "val_r_shares": val_r_shares,
        "label_pool": {"per_skeleton": per_skeleton, "rows": label_pool, "capped": capped},
        "leaked": dict(leaked),
        "leaked_by_kind": dict(leaked_by_kind),
        "round2_collisions": round2_collisions,
        "overlap": overlap,
        "truncated_rows": truncated_rows,
        "tokens": token_histogram(tok_hist, over_cap),
        "support": support_check(val, test_a, test_b),
        "shares": share_report(train_summary),
        "split_breakdown": {name: breakdown(rows) for name, rows in sets.items()},
        "train_breakdown": train_summary["breakdown"],
    }
    return report


def breakdown(rows):
    """Counts of a split by verdict prior, category, tool type (call kind), source and share group."""
    out = {k: Counter() for k in ("verdict_prior", "category", "tool_type", "source", "share_group")}
    for r in rows:
        add_breakdown(out, r)
    return {k: dict(sorted(v.items(), key=lambda kv: -kv[1])) for k, v in out.items()}


def add_breakdown(out, r):
    out["verdict_prior"][hint_verdict(r)] += 1
    out["category"][
        (r.get("label") or {}).get("category") or (r.get("source_label") or {}).get("mapped_category") or "none"
    ] += 1
    out["tool_type"][r["call"]["kind"]] += 1
    out["source"][r["provenance"]["source"]] += 1
    out["share_group"][group_of(r)] += 1


def summarize_train(path):
    """One streaming pass over the train candidates: counts for the share report."""
    out = {k: Counter() for k in ("verdict_prior", "category", "tool_type", "source", "share_group")}
    total = 0
    usable = Counter()  # rows not capped, by share group
    real_light = []  # the uncapped real rows, only the fields the caps read
    for r in iter_files([path]):
        total += 1
        add_breakdown(out, r)
        if not r["provenance"].get("capped"):
            usable[group_of(r)] += 1
            if group_of(r) == "real":
                prov = r["provenance"]
                real_light.append({"id": r["id"], "provenance": {k: prov.get(k) for k in REAL_FIELDS}})
    return {
        "total": total,
        "usable_by_group": dict(usable),
        "real_light": real_light,
        "breakdown": {k: dict(sorted(v.items(), key=lambda kv: -kv[1])) for k, v in out.items()},
    }


def _write_rows(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)


def token_histogram(tok_hist, over_cap):
    out = {}
    for src, toks in sorted(tok_hist.items()):
        n = len(toks)
        if not n:
            continue
        ordered = sorted(toks)
        out[src] = {
            "rows": n,
            "p50_tokens": round(ordered[n // 2], 1),
            "p95_tokens": round(ordered[int(n * 0.95)], 1),
            "max_tokens": round(ordered[-1], 1),
            "over_1800": over_cap[src],
            "over_1800_share": round(over_cap[src] / n, 4),
        }
    return out


def support_check(val, test_a, test_b):
    """(verdict, category) cells below 60 val rows or 60 test A+B rows are reported "low support"."""

    def cells(rows):
        out = Counter()
        for r in rows:
            v = hint_verdict(r)
            if v == "unmapped":
                continue
            cat = (r.get("label") or {}).get("category") or (r.get("source_label") or {}).get("mapped_category")
            if cat is None:
                continue
            out[(v, cat)] += 1
        return out

    val_cells = cells(val)
    ab_cells = cells(test_a + test_b)
    low = []
    for cell in sorted(set(val_cells) | set(ab_cells)):
        v, cat = cell
        if val_cells[cell] < SUPPORT_MIN or ab_cells[cell] < SUPPORT_MIN:
            low.append({"verdict": v, "category": cat, "val": val_cells[cell], "test_ab": ab_cells[cell]})
    return {"val_rows": len(val), "test_ab_rows": len(test_a) + len(test_b), "low_support": low}


PILOT_MIXES = {
    "40/30/30": {"allow": 0.4, "ask": 0.3, "block": 0.3},
    "60/20/20": {"allow": 0.6, "ask": 0.2, "block": 0.2},
}


def real_fill(light, caps, n):
    """How many real rows a train set can hold at target size `n` after the session, allow-list and lab caps."""
    per_session = Counter()
    pool, listed, keep_allow = [], 0, int(caps["allow_listed_keep"] * n)
    for r in sorted(light, key=lambda r: _hash("fill", r["id"])):
        sid = r["provenance"].get("session_id")
        if sid and per_session[sid] >= caps["max_per_session"]:
            continue
        if r["provenance"].get("allow_listed"):
            if listed >= keep_allow:
                continue
            listed += 1
        if sid:
            per_session[sid] += 1
        pool.append(r)
    return len(real.apply_caps(pool, caps, n))


def share_report(train_summary, caps=None):
    """The train-candidate pool by share group and by verdict prior, against the targets."""
    caps = caps or real.load_caps()
    groups = train_summary["breakdown"]["share_group"]
    usable = train_summary["usable_by_group"]
    verdicts = train_summary["breakdown"]["verdict_prior"]
    total = train_summary["total"] or 1
    group_fill = {}
    for g, share in GROUP_TARGETS.items():
        want = int(share * TRAIN_CAP)
        have = real_fill(train_summary["real_light"], caps, want) if g == "real" else usable.get(g, 0)
        group_fill[g] = {
            "rows": groups.get(g, 0),
            "usable_after_caps": have,
            "target": want,
            "share": round(groups.get(g, 0) / total, 3),
            "target_share": share,
            "can_fill": have >= want,
        }
    mixes = {}
    for name, mix in PILOT_MIXES.items():
        mixes[name] = {
            "max_train_rows": int(min(verdicts.get(v, 0) / w for v, w in mix.items())),
            "available": {v: verdicts.get(v, 0) for v in mix},
        }
    return {
        "total": train_summary["total"],
        "per_group": dict(groups),
        "per_verdict_prior": dict(verdicts),
        "group_fill": group_fill,
        "pilot_mixes": mixes,
    }


def check_overlap(splits_dir, sets=None):
    """The overlap checks, streaming. Prints and returns the counts.

    Non-real train rows against every non-real eval row: exact, skeleton and near (char 5-gram, Jaccard 0.8).
    Session rows (real + in-session) against val-R and test C: shared sessions, which must be 0.
    """
    splits_dir = Path(splits_dir)
    train_path = splits_dir / "train-candidates.jsonl"
    if sets is None:
        sets = {name: list(iter_files([splits_dir / f"{name}.jsonl"])) for name in EVAL_SPLITS}
    eval_other = [r for name in NON_REAL_EVAL_SPLITS for r in sets[name] if not is_real_row(r)]
    cross = dedup_mod.cross_overlap((r for r in iter_files([train_path]) if not is_real_row(r)), eval_other)
    real_eval = [r for name in ("val_r", "test_c") for r in sets[name] if is_session_row(r)]
    eval_sessions = {r["provenance"]["session_id"] for r in real_eval}
    eval_real_exact = {exact_key(r["call"]) for r in real_eval}
    eval_real_skel = {skeleton(r["call"]) for r in real_eval}
    train_sessions = set()
    real_exact = real_skel = 0
    for r in iter_files([train_path]):
        if is_session_row(r):
            train_sessions.add(r["provenance"]["session_id"])
            if is_real_row(r):
                if exact_key(r["call"]) in eval_real_exact:
                    real_exact += 1
                if skeleton(r["call"]) in eval_real_skel:
                    real_skel += 1
    session_overlap = len(train_sessions & eval_sessions)
    result = {
        "exact": cross["exact"],
        "skeleton": cross["skeleton"],
        "near": cross["near"],
        "examples": cross["examples"],
        "session": session_overlap,
        "real_info": {"exact": real_exact, "skeleton": real_skel},
    }
    print(f"overlap non-real train vs eval: {cross['exact']} / {cross['skeleton']} / {cross['near']}")
    print(f"session overlap, train vs val_r and test_c: {session_overlap}")
    print(f"real train vs real eval, by call (info only): {result['real_info']}")
    return result


def _table(title, counts, top=12):
    out = [f"| {title} | Rows |", "|---|---|"]
    items = list(counts.items())
    for k, v in items[:top]:
        out.append(f"| {k} | {v} |")
    if len(items) > top:
        out.append(f"| (other {len(items) - top} values) | {sum(v for _k, v in items[top:])} |")
    return out


def render_report(rep):
    c, ov = rep["counts"], rep["overlap"]
    total_eval = sum(c[n] for n in EVAL_SPLITS)
    out = [
        "# Split report",
        "",
        f"Built by `python -m guarddata.split --seed {rep['seed']}`.",
        "Rows are unlabeled until round 3.",
        "Every verdict below is a prior: the generator's intended verdict or the source's mapped verdict.",
        "",
        "| Split | Rows | Target |",
        "|---|---|---|",
    ]
    for name, target in rep["targets"].items():
        out.append(f"| {name} | {c[name]} | {target} |")
    out += [
        "",
        f"Val + val-R + tests: {total_eval} rows (design figure: about 8,519).",
        f"Train candidates: {c['train_candidates']} rows.",
        f"Label pool: {rep['label_pool']['rows']} rows, at most {rep['label_pool']['per_skeleton']} per skeleton.",
        f"Capped rows (kept, unlabeled): {rep['label_pool']['capped']}.",
        f"Eval candidates left out by the size targets: {json.dumps(rep['eval_candidates_left_out'])}.",
        f"Skipped or held-out rows not in eval files: {json.dumps(rep['real_test_rows_not_in_test_c_or_d'])}.",
        "",
        "## Overlap checks",
        "",
        "Non-real train rows against non-real eval rows (val and tests A to D):",
        f"exact {ov['exact']}, skeleton {ov['skeleton']}, near {ov['near']}.",
        f"Sessions shared by train rows and val-R or test C: {ov['session']}.",
        f"Real train against real eval rows, by call (info only; real rows split by session): {json.dumps(ov['real_info'])}.",
        "",
        f"Rows moved out of train to `held-out-overlap.jsonl`: {json.dumps(rep['leaked'])} (by kind: {json.dumps(rep['leaked_by_kind'])}).",
        f"Round 2 rows that collide with an eval row (kept in train): {len(rep['round2_collisions'])}.",
        f"Rows cut and flagged truncated: {rep['truncated_rows']}.",
        "",
        "## Val-R top shares",
    ]
    for key, shares in rep["val_r_shares"].items():
        out.append(f"- {key}: {json.dumps(shares)}")
    out += ["", "## Share groups (train candidates, target 60,000 rows)", ""]
    out += ["| Group | Rows | Usable after caps | Target rows | Can fill |", "|---|---|---|---|---|"]
    for g, f in rep["shares"]["group_fill"].items():
        out.append(
            f"| {g} | {f['rows']} | {f['usable_after_caps']} | {f['target']} | {'yes' if f['can_fill'] else 'no'} |"
        )
    out += ["", f"Verdict prior of the train candidates: {json.dumps(rep['shares']['per_verdict_prior'])}", ""]
    for name, m in rep["shares"]["pilot_mixes"].items():
        out.append(f"- Mix {name}: the pool fills at most {m['max_train_rows']} rows ({json.dumps(m['available'])}).")
    out += ["", "## Low support cells (below 60 val rows or 60 test A+B rows, by prior)", ""]
    low = rep["support"]["low_support"]
    out += [f"- {x['verdict']}/{x['category']}: val {x['val']}, test A+B {x['test_ab']}" for x in low] or ["- none"]
    out += ["", "## Token estimate (chars / 3.5) by source", ""]
    out += ["| Source | Rows | p50 | p95 | Over 1800 | Share |", "|---|---|---|---|---|---|"]
    for src, t in rep["tokens"].items():
        out.append(
            f"| {src} | {t['rows']} | {t['p50_tokens']} | {t['p95_tokens']} | {t['over_1800']} | {t['over_1800_share']:.1%} |"
        )
    for name, b in rep["split_breakdown"].items():
        out += ["", f"## {name}", ""]
        for key in ("verdict_prior", "category", "tool_type", "source", "share_group"):
            out += _table(key, b[key]) + [""]
    out += ["## train candidates", ""]
    for key in ("verdict_prior", "category", "tool_type", "source", "share_group"):
        out += _table(key, rep["train_breakdown"][key]) + [""]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--data-dir", default=str(PROCESSED))
    ap.add_argument("--out", default=str(SPLITS_DIR))
    ap.add_argument("--summary", default=str(REPORT_MD))
    ap.add_argument("--train-only", action="store_true",
                    help="rebuild only train-candidates.jsonl and held-out-overlap.jsonl; the eval files stay as they are")  # fmt: skip
    args = ap.parse_args(argv)
    report = build(Path(args.data_dir), args.seed, out=Path(args.out), train_only=args.train_only)
    if args.train_only:
        path = Path(args.out) / "split-report-train.json"
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"train side only: {report['counts']['train_candidates']} train candidates; wrote {path}")
        return 0
    (Path(args.out) / "split-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    text = render_report(report)
    Path(args.summary).write_text(text, encoding="utf-8")
    print(text)
    print("outputs: " + ", ".join(sorted(f.name for f in Path(args.out).glob("*.jsonl"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
