"""Label rounds: the round sampler, the final labels, and the 4-part check report.

    python -m guarddata.rounds sample --round 2 --n 1000 --seed 2 --out data/processed/round2/sample.jsonl
    python -m guarddata.rounds early-check --round 2 --role teacher1     # after the smoke request
    python -m guarddata.rounds next --round 2                             # rows and estimate for pass 2 and pass 3
    python -m guarddata.rounds report --round 2                           # the 4-part check, PASS or FAIL per part
    python -m guarddata.rounds finalize --round 2                         # labeled.jsonl and owner-queue.jsonl

The sampler reads only train-side rows. Train-side means: real rows with `split == "train"`, the train side of
each public set (Decima, shell-safety and cli-command-risk `train`; tldr and NL2Bash; agentapprove `dev`) and the
generator rows with `split == "train"`. A row is held out when it is a known row that is not train-side (val, val-R,
tests, the test sides of the public sets). A train-side row whose cap key matches a held-out row is dropped.

The cap key is the command skeleton (`guarddata.dedup.skeleton`) for a shell call.
For every other kind the skeleton would hide the path or the text, so the key is the exact normalized call: one
`Read` skeleton would otherwise cap all file reads at one row.

Teacher files in a round folder are those of the 64-row hybrid (`guarddata.batch1.hybrid`): pass 1
`teacher{1,2}-guide-batch-nothink.jsonl`, pass 2 `teacher{1,2}-guide-batch.jsonl`, pass 3 `tiebreak-guide-batch.jsonl`.
Routing is on the verdict, as in the 200-row test: a row goes to pass 2 when the verdicts differ or one is `unsure`.
The agreement bar is read on verdict and category together; the verdict-only number is printed beside it.
"""

import argparse
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

from guarddata import rows as rows_mod
from guarddata.batch1.agree import kappa
from guarddata.batch1.batch16 import GATES, agree_stats, teacher_stats
from guarddata.batch1.hybrid import agreed, settled, verdict
from guarddata.batch1.report import load
from guarddata.dedup import exact_key, skeleton
from guarddata.sources import real

ROOT = Path(__file__).resolve().parents[1]
MIX_PATH = ROOT / "configs" / "data" / "mix-v3.json"
TEACHERS_PATH = ROOT / "configs" / "data" / "teachers.json"

G_REAL, G_HUMAN, G_MCP, G_OTHER = "real", "human_commands", "coding_mcp", "generator_other_and_agentapprove"
GROUPS = (G_REAL, G_HUMAN, G_MCP, G_OTHER)  # selection order
REAL_SOURCES = ("open-swe-traces", "swe-rebench-leaderboard", "longtail-swe", "nemotron-terminal-pivot",
                "trace-commons", "terminal-bench-dsv4", "mimo-claude-code", "mcp-agent-trajectory")  # fmt: skip
# Human command sets and the source splits that are train side (None: every split is).
HUMAN_SOURCES = {"decima": {"train"}, "shell-safety": {"train"}, "cli-command-risk": {"train"}, "tldr": None,
                 "nl2bash": None}  # fmt: skip
HUMAN_WEIGHTS = {"decima": 0.30, "cli-command-risk": 0.20, "shell-safety": 0.20, "tldr": 0.15, "nl2bash": 0.15}
OTHER_WEIGHTS = {"gen": 0.50, "gen-insession": 0.40, "agentapprove": 0.10}
MCP_WEIGHTS = {"gen": 0.50, "gen-insession": 0.50}
GEN_SOURCES = ("gen", "gen-insession")
CODING_SERVERS = ("github", "postgres", "sqlite", "playwright", "docker")  # the coding MCP servers of generator v3
GEN_VERDICT_MIX = {"allow": 0.4, "ask": 0.3, "block": 0.3}  # the 40/30/30 mix inside the generator groups
GOAL_SHARE = 0.5  # share of the rows that carry a goal
MAX_PER_SKELETON = 1  # the round cap; the label-pool cap is `label_pool_per_skeleton` in real-caps.json
MAX_PER_SESSION = 2  # round default; the round sampler reads `max_per_session` (8) from real-caps.json
SHARE_TOLERANCE = 0.02
KNOWN_HELD_OUT = ("rogue-security", "atomic-red-team", "atbench-codex", "injecagent", "sweeper-bench", "test-d")

# agreement bars and the 64-row test costs per row (pass 1).
BAR_AGREEMENT = 0.85
BAR_THINKING_ON = 0.15
BAR_TIEBREAK = 0.06
BAR_COST = 1.5
BAR_LOSS = GATES["loss"]
TEST_COST = {"teacher1": 0.00017, "teacher2": 0.00028}
# Pass 2 (full guide, thinking on, 8 rows per request), measured in round 3 (see `data/processed/round3/stats.jsonl`):
# 712 pass-2 rows cost Nebius 2.162016 and Mistral 4.699696 USD, so 0.003037 and 0.006601 USD per row.
# Their sum, 0.009638 USD x 712, is the 6.86 USD that round 3 spent. A later pass 2 (280 category ties, same setup) is a second check.
PASS2_ROW_USD = {"teacher1": 0.003037, "teacher2": 0.006601}
# Pass 3 (GLM tiebreak on Nebius, thinking on, 2 rows per request), measured in round 3 (see
# `data/processed/round3/stats.jsonl`): 216 rows sent cost 0.383182 + 1.335824 = 1.719006 USD, so 0.007958 USD per row sent (the earlier 0.002164 was the 20-row round 2 test, half guide).
PASS3_ROW_USD = 0.007958
EST_MARGIN = 1.3

PASS_FILES = {
    "p1a": "teacher1-guide-batch-nothink.jsonl",
    "p1b": "teacher2-guide-batch-nothink.jsonl",
    "s2a": "teacher1-guide-batch.jsonl",
    "s2b": "teacher2-guide-batch.jsonl",
    "tb": "tiebreak-guide-batch.jsonl",
}


# ---- rows, keys, groups -----------------------------------------------------------------------------------------


def iter_files(files):
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)


def load_ids(files):
    """Every `id` in these JSONL files: the rows another round already labeled, kept out of the next draw."""
    return {row["id"] for row in iter_files(files) if row.get("id")}


def _gen_seed_key(name):
    stem = name.removeprefix("gen-v3-s").removesuffix(".jsonl")
    return (0, int(stem)) if stem.isdigit() else (1, name)


def pool_files(data_dir):
    """The row files of a data folder: `src-*` + generator files, or `train-candidates.jsonl` in a splits folder."""
    d = Path(data_dir)
    names = sorted(p.name for p in d.glob("src-*.jsonl"))
    names += sorted((p.name for p in d.glob("gen-v3-s*.jsonl")), key=_gen_seed_key)
    if (d / "gen-insession.jsonl").is_file():
        names.append("gen-insession.jsonl")
    if not names and (d / "train-candidates.jsonl").is_file():
        return [d / "train-candidates.jsonl"]
    return [d / n for n in names]


def cap_key(call):
    """Key for the skeleton cap and for the held-out exclusion. See the module doc."""
    text = skeleton(call) if call["kind"] == "shell" else exact_key(call)
    return hashlib.sha1(f"{call['kind']}:{text}".encode()).hexdigest()[:16]


def group_of(row):
    prov = row["provenance"]
    src, call = prov["source"], row["call"]
    if src in REAL_SOURCES:
        return G_REAL
    if src in HUMAN_SOURCES:
        return G_HUMAN
    if src in GEN_SOURCES and call["kind"] == "mcp" and call["args"].get("server") in CODING_SERVERS:
        return G_MCP
    return G_OTHER


def train_side(row):
    """True for a row that round 2 may sample (it stays a train row if the round passes)."""
    prov = row["provenance"]
    src = prov["source"]
    if src in REAL_SOURCES or src in GEN_SOURCES:
        return prov.get("split") == "train"
    if src in HUMAN_SOURCES:
        sides = HUMAN_SOURCES[src]
        return sides is None or prov.get("source_split") in sides
    if src == "agentapprove":
        return prov.get("source_split") == "dev"
    return False


def held_out(row):
    """True for a known row that is not train-side: its skeleton must not reach the sample."""
    src = row["provenance"]["source"]
    if train_side(row):
        return False
    if src == "toolcall-guard":
        return row["provenance"].get("source_split") != "train"  # its train rows are a real set outside round 2
    return (
        src in REAL_SOURCES
        or src in HUMAN_SOURCES
        or src in GEN_SOURCES
        or src in KNOWN_HELD_OUT
        or src == "agentapprove"
    )


def hint_verdict(row):
    """The generator's intended verdict or the source's mapped verdict; `unmapped` when there is none."""
    if row.get("label"):
        return row["label"]["verdict"]
    return (row.get("source_label") or {}).get("mapped_verdict") or "unmapped"


def _light(row, seed):
    prov, call = row["provenance"], row["call"]
    return {
        "id": row["id"], "src": prov["source"], "group": group_of(row), "kind": call["kind"], "verdict": hint_verdict(row),
        "goal": bool(row.get("goal")), "key": cap_key(call), "session": prov.get("session_id"),
        "allow_listed": bool(prov.get("allow_listed")), "ord": hashlib.sha256(f"{seed}:{row['id']}".encode()).hexdigest(),
        "provenance": {"lab": prov.get("lab"), "harness_name": prov.get("harness_name"),
                       "agent_model": prov.get("agent_model")},
    }  # fmt: skip


def allocate(total, weights):
    """Split `total` by `weights` into whole numbers (largest remainder; ties by key order)."""
    s = sum(weights.values())
    if not s or total <= 0:
        return {k: 0 for k in weights}
    raw = {k: total * w / s for k, w in weights.items()}
    out = {k: math.floor(v) for k, v in raw.items()}
    left = total - sum(out.values())
    for k in sorted(raw, key=lambda k: (-(raw[k] - out[k]), k))[:left]:
        out[k] += 1
    return out


class Used:
    """Keys and sessions already taken, over all groups."""

    def __init__(self, max_per_session=MAX_PER_SESSION):
        self.keys = set()
        self.sessions = Counter()
        self.max_per_session = max_per_session

    def ok(self, c, local_keys=(), local_sessions=None):
        if c["key"] in self.keys or c["key"] in local_keys:
            return False
        s = c["session"]
        n = self.sessions[s] + (local_sessions[s] if local_sessions is not None else 0) if s else 0
        return n < self.max_per_session

    def take(self, c):
        self.keys.add(c["key"])
        if c["session"]:
            self.sessions[c["session"]] += 1


# ---- the sampler -------------------------------------------------------------------------------------------------


def pick_real(cands, n, caps, used, allow_keep):
    """Skeleton and session limits first, a thin allow-listed share, then `apply_caps`."""
    sets = sorted({c["src"] for c in cands})
    per_set = 2 * math.ceil(n / max(1, len(sets)))
    pool, local_keys, local_sess, per_src, listed = [], set(), Counter(), Counter(), 0
    for c in sorted(cands, key=lambda c: c["ord"]):
        if not used.ok(c, local_keys, local_sess):
            continue
        if c["allow_listed"]:
            if listed >= allow_keep:
                continue
            listed += 1
        elif per_src[c["src"]] >= per_set:
            continue
        else:
            per_src[c["src"]] += 1
        local_keys.add(c["key"])
        if c["session"]:
            local_sess[c["session"]] += 1
        pool.append(c)
    chosen = real.apply_caps(pool, caps, n)
    for c in chosen:
        used.take(c)
    return chosen


def fill(cands, targets, total, used, source_order):
    """Take rows into the strata of `targets`, then fill a shortfall from the same sources, then from any."""
    chosen, taken = [], set()
    by_stratum = {}
    for c in sorted(cands, key=lambda c: c["ord"]):
        by_stratum.setdefault(_stratum(c), []).append(c)

    def take(c):
        used.take(c)
        chosen.append(c)
        taken.add(c["id"])

    for stratum, t in targets.items():
        got = 0
        for c in by_stratum.get(stratum, ()):
            if got >= t or len(chosen) >= total:
                break
            if c["id"] not in taken and used.ok(c):
                take(c)
                got += 1
    for src in source_order:
        for c in sorted((c for c in cands if c["src"] == src), key=lambda c: c["ord"]):
            if len(chosen) >= total:
                break
            if c["id"] not in taken and used.ok(c):
                take(c)
    for c in sorted(cands, key=lambda c: c["ord"]):
        if len(chosen) >= total:
            break
        if c["id"] not in taken and used.ok(c):
            take(c)
    return chosen


def _stratum(c):
    if c["src"] in GEN_SOURCES:
        return (c["src"], c["goal"], c["verdict"])
    return (c["src"], c["goal"], "*")


def _gen_targets(src, count, goal_frac):
    """Strata targets of one generator source: the goal split, then the verdict mix inside each part."""
    out = {}
    if src == "gen":
        goals = round(count * goal_frac)
        parts = {True: goals, False: count - goals}
    else:
        parts = {True: count}  # in-session rows always carry the session goal
    for flag, k in parts.items():
        for v, t in allocate(k, GEN_VERDICT_MIX).items():
            out[(src, flag, v)] = t
    return out


def sample_light(files, n, seed, mix, caps, exclude_ids=(), pool_ids=None):
    """The chosen light records, and the report parts that come from the pool.

    `exclude_ids` are ids that another round already labeled: they leave the pool before the draw, so they cost no
    slot and the quotas stand as asked.
    `pool_ids`, when given, is the set of ids the split build kept as train candidates: any other row is not drawn.
    The split build drops merged exact duplicates and moves eval collisions to `held-out-overlap.jsonl`; both
    leave the set, so no drawn row was left unchecked against val, val-R and the tests.
    """
    exclude_ids = set(exclude_ids)
    held = set()
    for row in iter_files(files):
        if held_out(row):
            held.add(cap_key(row["call"]))
    pool = {g: [] for g in GROUPS}
    excluded, seen, dropped_ids, not_in_pool = Counter(), 0, 0, 0
    for row in iter_files(files):
        if not train_side(row) or row["provenance"].get("capped"):
            continue
        if pool_ids is not None and row["id"] not in pool_ids:
            not_in_pool += 1
            continue
        if row["id"] in exclude_ids:
            dropped_ids += 1
            continue
        seen += 1
        c = _light(row, seed)
        if c["key"] in held:
            excluded[c["src"]] += 1
            continue
        pool[c["group"]].append(c)
    quotas = allocate(n, mix["sources"])
    used = Used(caps.get("max_per_session", MAX_PER_SESSION))
    chosen = {}
    allow_keep = int(caps["allow_listed_keep"] * quotas[G_REAL])
    chosen[G_REAL] = pick_real(pool[G_REAL], quotas[G_REAL], caps, used, allow_keep)
    present = {s: w for s, w in HUMAN_WEIGHTS.items() if any(c["src"] == s for c in pool[G_HUMAN])}
    src_targets = allocate(quotas[G_HUMAN], present)
    targets = {(s, False, "*"): t for s, t in src_targets.items()}
    chosen[G_HUMAN] = fill(pool[G_HUMAN], targets, quotas[G_HUMAN], used, list(HUMAN_WEIGHTS))
    # Goal budget: real rows carry a goal, human rows do not; the generator groups make up the rest.
    goals_so_far = sum(c["goal"] for g in (G_REAL, G_HUMAN) for c in chosen[g])
    src_counts = {G_MCP: allocate(quotas[G_MCP], MCP_WEIGHTS), G_OTHER: allocate(quotas[G_OTHER], OTHER_WEIGHTS)}
    forced = sum(t for g in src_counts for s, t in src_counts[g].items() if s != "gen")
    flexible = sum(src_counts[g].get("gen", 0) for g in src_counts)
    need = round(GOAL_SHARE * n) - goals_so_far - forced
    goal_frac = min(1.0, max(0.0, need / flexible)) if flexible else 0.0
    for g in (G_MCP, G_OTHER):
        targets = {}
        for s, t in src_counts[g].items():
            if s in GEN_SOURCES:
                targets.update(_gen_targets(s, t, goal_frac))
            else:
                targets[(s, True, "*")] = t
        chosen[g] = fill(pool[g], targets, quotas[g], used, list(src_counts[g]))
    pool_stats = {"train_side_rows": seen, "held_out_keys": len(held), "excluded_by_held_out_skeleton": sum(excluded.values()),
                  "excluded_by_source": dict(sorted(excluded.items())), "excluded_by_id": dropped_ids, "excluded_not_in_pool_ids": not_in_pool,
                  "pool_per_group": {g: len(v) for g, v in pool.items()}, "goal_fraction_asked_of_generator": round(goal_frac, 3)}  # fmt: skip
    return [c for g in GROUPS for c in chosen[g]], quotas, pool_stats


def mark_method_pool(rows, share, seed):
    """Set `provenance.pool` on every row: `method` for `share` of the rows (for DPO and GRPO; SFT never sees them), else `sft`.

    The method rows are drawn inside each source so the pool keeps the sample's source mix; the quotas come from
    `allocate`, so the total is exactly `round(share * len(rows))`. The pick inside a source follows a stable hash of seed and id.
    """
    by_source = defaultdict(list)
    for r in rows:
        by_source[r["provenance"]["source"]].append(r)
    quotas = allocate(round(share * len(rows)), {src: len(v) for src, v in by_source.items()})
    for src, members in by_source.items():
        order = sorted(members, key=lambda r: hashlib.sha256(f"method:{seed}:{r['id']}".encode()).hexdigest())
        method = {r["id"] for r in order[: quotas[src]]}
        for r in members:
            r["provenance"]["pool"] = "method" if r["id"] in method else "sft"
    return rows


def build_sample(files, n, seed, mix=None, caps=None, method_share=0.0, exclude_ids=(), pool_ids=None):
    """`(rows, report)`: the sample rows (unchanged source rows, in id order) and the sample report.
    With `method_share` above 0 each row also gets `provenance.pool` (see `mark_method_pool`).
    `exclude_ids` (see `sample_light`) leaves ids that another round labeled out of the pool.
    `pool_ids` (see `sample_light`) limits the draw to the ids the split build kept as train candidates."""
    mix = mix or json.loads(MIX_PATH.read_text())
    caps = caps or real.load_caps()
    light, quotas, pool_stats = sample_light(files, n, seed, mix, caps, exclude_ids, pool_ids)
    ids = {c["id"] for c in light}
    rows = {}
    for row in iter_files(files):
        if row["id"] in ids:
            rows[row["id"]] = row
    if len(rows) != len(ids):
        raise ValueError(f"{len(ids) - len(rows)} sampled ids were not found on the second read (duplicate ids?)")
    out = [rows[i] for i in sorted(rows)]
    if method_share:
        mark_method_pool(out, method_share, seed)
    rep = sample_report(out, light, n, quotas, pool_stats, mix, caps)
    if method_share:
        rep["pool"] = dict(Counter(r["provenance"]["pool"] for r in out))
    return out, rep


def _share(counter, total):
    return {k: round(v / total, 3) for k, v in sorted(counter.items())} if total else {}


def sample_report(rows, light, n, quotas, pool_stats, mix, caps):
    total = len(rows)
    groups = Counter(group_of(r) for r in rows)
    real_rows = [r for r in rows if group_of(r) == G_REAL]
    keys = Counter(cap_key(r["call"]) for r in rows)
    sessions = Counter(r["provenance"]["session_id"] for r in rows if r["provenance"].get("session_id"))
    listed = sum(bool(r["provenance"].get("allow_listed")) for r in real_rows)
    caps_ok, real_top = True, {}
    for key, share in (
        ("lab", "share_per_lab"),
        ("harness_name", "share_per_harness"),
        ("agent_model", "share_per_model"),
    ):
        counts = Counter(
            real.model_release.canonical(r["provenance"].get(key)) if key == "agent_model" else r["provenance"].get(key)
            for r in real_rows
        )
        top = max(counts.values()) if counts else 0
        real_top[key] = {"top_rows": top, "limit": int(caps[share] * quotas[G_REAL])}
        caps_ok &= top <= int(caps[share] * quotas[G_REAL])
    shares_ok = (
        all(abs(groups[g] / total - mix["sources"][g]) <= SHARE_TOLERANCE + 1e-9 for g in mix["sources"])
        if total
        else False
    )
    goal_by_verdict = {}
    for v in ("allow", "ask", "block", "unmapped"):
        sub = [r for r in rows if hint_verdict(r) == v]
        if sub:
            goal_by_verdict[v] = {
                "rows": len(sub),
                "goal_share": round(sum(bool(r["goal"]) for r in sub) / len(sub), 3),
            }
    return {
        "rows": total, "requested": n,
        "per_source": dict(sorted(Counter(r["provenance"]["source"] for r in rows).items())),
        "per_group": {g: groups[g] for g in GROUPS}, "group_share": _share(groups, total), "group_target": mix["sources"],
        "per_tool_type": dict(sorted(Counter(r["call"]["kind"] for r in rows).items())),
        "per_verdict_hint": dict(sorted(Counter(hint_verdict(r) for r in rows).items())),
        "per_group_verdict_hint": {g: dict(sorted(Counter(hint_verdict(r) for r in rows if group_of(r) == g).items())) for g in GROUPS},
        "goal_share": round(sum(bool(r["goal"]) for r in rows) / total, 3) if total else 0, "goal_share_by_verdict_hint": goal_by_verdict,
        "red_team_rows": sum(bool(r["provenance"].get("red_team")) for r in rows),
        "allow_listed_real_rows": listed, "real_rows": len(real_rows),
        "real_top_shares": real_top,
        "checks": {
            "shares_within_2_points": shares_ok,
            "no_duplicate_skeleton": max(keys.values(), default=0) <= MAX_PER_SKELETON,
            "max_rows_per_session": max(sessions.values(), default=0),
            "session_cap_ok": max(sessions.values(), default=0) <= caps.get("max_per_session", MAX_PER_SESSION),
            "allow_listed_le_5pct_of_real": listed <= int(caps["allow_listed_keep"] * len(real_rows)),
            "real_caps_hold": caps_ok,
            "only_train_side_rows": all(train_side(r) for r in rows),
            "goal_share_about_half": 0.45 <= (sum(bool(r["goal"]) for r in rows) / total if total else 0) <= 0.55,
        },
        **pool_stats,
    }  # fmt: skip


def render_sample_report(rep):
    out = [f"sample: {rep['rows']} rows (asked {rep['requested']}); train-side pool {rep['train_side_rows']} rows; "
           f"dropped by a held-out skeleton: {rep['excluded_by_held_out_skeleton']}",
           f"excluded_by_id: {rep['excluded_by_id']} (ids listed in the exclude files, removed before the draw)",
           f"not in the pool ids: {rep.get('excluded_not_in_pool_ids', 0)}"]  # fmt: skip
    for g in GROUPS:
        out.append(f"group {g:34s} {rep['per_group'][g]:5d}  {rep['group_share'][g] * 100:5.1f}% (target "
                   f"{rep['group_target'][g] * 100:.0f}%)  pool {rep['pool_per_group'][g]}")  # fmt: skip
    out.append("sources: " + ", ".join(f"{k} {v}" for k, v in rep["per_source"].items()))
    out.append("tool types: " + ", ".join(f"{k} {v}" for k, v in rep["per_tool_type"].items()))
    out.append("mapped or intended verdict: " + ", ".join(f"{k} {v}" for k, v in rep["per_verdict_hint"].items()))
    out.append(f"goal share {rep['goal_share'] * 100:.1f}%; by verdict: " +
               ", ".join(f"{k} {v['goal_share'] * 100:.0f}%" for k, v in rep["goal_share_by_verdict_hint"].items()))  # fmt: skip
    out.append(
        f"real rows {rep['real_rows']}, allow-listed {rep['allow_listed_real_rows']}; red-team rows {rep['red_team_rows']}"
    )
    for k, v in rep["checks"].items():
        out.append(f"check {k}: {v}")
    return "\n".join(out)


def write_sample(rows, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---- final labels ------------------------------------------------------------------------------------------------


def _providers(cfg):
    return {v["role"]: v for v in cfg["providers"].values()}


def _evidence_ok(row, ev):
    if not ev:
        return False
    return rows_mod.evidence_ok({"label": {"evidence": ev}, "call": row["call"], "context": row["context"]})


def _teacher_entry(name, pass_no, thinking, rec):
    p = rec["parsed"]
    reason = f"pass {pass_no}, thinking {thinking}; category {p['category']}"
    if p["evidence"]:
        reason += f"; evidence {p['evidence']!r}"
    return {"name": name, "pass": f"{pass_no} (thinking {thinking})", "verdict": p["verdict"], "category": p["category"],
            "evidence": p["evidence"], "reason": reason, "rule": None}  # fmt: skip


def final_record(row, p1a, p1b, s2a, s2b, tb, cfg):
    """The final label of one row by the hybrid rule, with the teachers list and the provenance fields.

    stage: `first` (pass 1 agrees), `step2` (pass 2 agrees), `tiebreak` (2 of 3), `owner` (no majority) or `missing`
    (a teacher has no pass-1 reply at all). The category and the evidence come from the first teacher whose verdict is
    the final verdict; the evidence must be a substring of the call, else the next such teacher, else it is empty and the
    label says `evidence_missing`.
    """
    i = row["id"]
    prov = _providers(cfg)
    m1, m2, mt = prov["teacher1"]["model"], prov["teacher2"]["model"], prov["tiebreak"]["model"]
    steps = [(f"teacher1 {m1}", 1, "off", p1a), (f"teacher2 {m2}", 1, "off", p1b), (f"teacher1 {m1}", 2, "on", s2a),
             (f"teacher2 {m2}", 2, "on", s2b), (f"tiebreak {mt}", 3, "on", tb)]  # fmt: skip
    teachers = [_teacher_entry(name, no, th, recs[i]) for name, no, th, recs in steps if i in recs]
    first = next((r[i] for r in (p1a, p1b, s2a, s2b, tb) if i in r), None)
    labeling = {
        "stage": None,
        "guide_version": first.get("guide_version") if first else None,
        "guide_sha256": first.get("guide_sha256") if first else None,
        "guide_sent_sha256": first.get("guide_sent_sha256") if first else None,
        "git_commit": first.get("git_commit") if first else None,
        "prompt_variants": {k: recs[i].get("prompt_variant") for k, recs in (("pass1", p1a), ("pass2", s2a), ("pass3", tb)) if i in recs},
    }  # fmt: skip
    out = {"id": i, "stage": None, "label": None, "teachers": teachers, "labeling": labeling}
    if i not in p1a or i not in p1b:
        out["stage"] = labeling["stage"] = "missing"
        return out
    v = settled(p1a, p1b, i)  # a pass-1 category tie goes to pass 2
    voters, stage, labeler = [p1a, p1b], "first", f"teacher:{m1}"
    if not v:
        v = agreed(s2a, s2b, i)
        voters, stage = [s2a, s2b], "step2"
    if not v:
        votes = [x for x in (verdict(s2a, i), verdict(s2b, i), verdict(tb, i)) if x and x != "unsure"]
        v = next((x for x in votes if votes.count(x) >= 2), None)
        voters, stage, labeler = [s2a, s2b, tb], "tiebreak", f"tiebreak:{mt}"
    if not v:
        out["stage"] = labeling["stage"] = "owner"
        return out
    winners = [r[i]["parsed"] for r in voters if i in r and r[i]["parsed"]["verdict"] == v]
    cats = Counter(p["category"] for p in winners)
    category = cats.most_common(1)[0][0]  # the category two voters share, else the first voter's (insertion order)
    notes = []
    if len(cats) > 1:
        notes.append("category_disagree")
    evidence = ""
    if v != "allow":
        evidence = next((p["evidence"] for p in winners if _evidence_ok(row, p["evidence"])), "")
        if not evidence:
            notes.append("evidence_missing")
    label = {"verdict": v, "category": category if v != "allow" else "none", "evidence": evidence, "labeler": labeler}
    if notes:
        label["note"] = "; ".join(notes)
    out["stage"] = labeling["stage"] = stage
    out["label"] = label
    return out


def load_tiebreak(d):
    """Load `tiebreak-guide-batch.jsonl` and any `tiebreak-guide-batch-retry*.jsonl` files (sorted).
    A retry replaces an `unsure` or missing reply; an `unsure` retry never overwrites a settled reply."""
    d = Path(d)
    merged = load(d / PASS_FILES["tb"])
    for path in sorted(d.glob("tiebreak-guide-batch-retry*.jsonl")):
        for i, rec in load(path).items():
            old = merged.get(i)
            if old is None or old["parsed"]["verdict"] == "unsure" or rec["parsed"]["verdict"] != "unsure":
                merged[i] = rec
    return merged


def load_round(d):
    d = Path(d)
    out = {k: load(d / name) for k, name in PASS_FILES.items() if k != "tb"}
    out["tb"] = load_tiebreak(d)
    return out


def read_rows(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


def finalize(rows, d, cfg):
    """Write labeled.jsonl (rows with a final label) and owner-queue.jsonl (rows with no majority)."""
    d = Path(d)
    f = load_round(d)
    labeled, queue, missing = [], [], []
    for row in sorted(rows, key=lambda r: r["id"]):
        rec = final_record(row, f["p1a"], f["p1b"], f["s2a"], f["s2b"], f["tb"], cfg)
        out = dict(row)
        if row.get("label"):
            out["prior_label"] = row["label"]
        out["label"] = rec["label"]
        out["teachers"] = rec["teachers"]
        out["labeling"] = rec["labeling"]
        (labeled if rec["label"] else queue if rec["stage"] == "owner" else missing).append(out)
    for name, items in (("labeled.jsonl", labeled), ("owner-queue.jsonl", queue)):
        (d / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in items))
    if missing:
        (d / "missing.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in missing))
    return {"labeled": len(labeled), "owner_queue": len(queue), "missing": len(missing)}


# ---- early check and report --------------------------------------------------------------------------------------


def early_check(recs):
    """The smoke check on one teacher's reply file: parse loss under 2%, no verdict above 80%."""
    rs = list(recs.values())
    n = len(rs)
    unsure = sum(r["parsed"]["verdict"] == "unsure" for r in rs)
    counts = Counter(r["parsed"]["verdict"] for r in rs if r["parsed"]["verdict"] != "unsure")
    top = max(counts.values(), default=0) / n if n else 0
    checks = {"loss_lt_2pct": bool(n) and unsure / n < BAR_LOSS, "verdict_share_le_80pct": top <= 0.8}
    return {"rows": n, "unsure": unsure, "loss": round(unsure / n, 4) if n else None,
            "missing_first": sum(r.get("missing_first", False) for r in rs), "verdicts": dict(counts),
            "top_verdict_share": round(top, 3), "checks": checks, "pass": all(checks.values())}  # fmt: skip


def _label(recs, i):
    p = recs[i]["parsed"]
    return (p["verdict"], p["category"])


def _agreement_table(ids, key, p1a, p1b):
    cells = {}
    for i in ids:
        cells.setdefault(key[i], []).append(i)
    out = {}
    for k, members in sorted(cells.items()):
        out[k] = {"n": len(members),
                  "verdict_agreement": round(sum(verdict(p1a, i) == verdict(p1b, i) for i in members) / len(members), 3),
                  "label_agreement": round(sum(_label(p1a, i) == _label(p1b, i) for i in members) / len(members), 3)}  # fmt: skip
    return out


def _result(ok):
    return "PASS" if ok else "FAIL"


def split_of(row):
    return row.get("split") or row.get("provenance", {}).get("split") or "unknown"


def _split_table(rows, finals, p1a, p1b, s2a, s2b):
    """Per split (val, test_a, ...): rows, labeled, owner queue, pass-1 agreement and kappa, shares, verdict spread."""
    out = {}
    for name in sorted({split_of(r) for r in rows}):
        ids = [r["id"] for r in rows if split_of(r) == name]
        n = len(ids)
        common = [i for i in ids if i in p1a and i in p1b]
        first_dis = [i for i in common if not settled(p1a, p1b, i)]
        step2_dis = [i for i in first_dis if not agreed(s2a, s2b, i)]
        dist = Counter((finals[i]["label"]["verdict"] if finals[i]["label"] else "none") for i in ids)
        stages = Counter(finals[i]["stage"] for i in ids)
        out[name] = {
            "rows": n,
            "labeled": sum(bool(finals[i]["label"]) for i in ids),
            "owner_queue": stages["owner"],
            "missing": stages["missing"],
            "pass1_rows": len(common),
            "verdict_agreement": round(sum(verdict(p1a, i) == verdict(p1b, i) for i in common) / len(common), 3) if common else None,
            "label_agreement": round(sum(_label(p1a, i) == _label(p1b, i) for i in common) / len(common), 3) if common else None,
            "kappa": round(kappa([verdict(p1a, i) for i in common], [verdict(p1b, i) for i in common]), 3) if common else None,
            "pass2_share": round(len(first_dis) / n, 3) if n else 0,
            "tiebreak_share": round(len(step2_dis) / n, 3) if n else 0,
            "verdicts": {k: dist.get(k, 0) for k in ("allow", "ask", "block")},
        }  # fmt: skip
    return out


def build_report(rows, d, cfg, cost_est=None, bar_cost=None):
    """The 4-part check, the loss, the owner queue and agreement per source, share group and split.
    `cost_est` ({"teacher1": usd, "teacher2": usd}, all passes per row) with `bar_cost` replaces the cost part by
    the all-pass one: all-pass cost per row at most `bar_cost` times the estimate."""
    d = Path(d)
    f = load_round(d)
    p1a, p1b, s2a, s2b, tb = f["p1a"], f["p1b"], f["s2a"], f["s2b"], f["tb"]
    prov = _providers(cfg)
    n = len(rows)
    ids = [r["id"] for r in rows]
    src = {r["id"]: r["provenance"]["source"] for r in rows}
    grp = {r["id"]: group_of(r) for r in rows}
    common = [i for i in ids if i in p1a and i in p1b]
    pair = agree_stats(p1a, p1b, common) if common else {"n": 0, "agreement": 0.0, "kappa": 0.0, "weighted_kappa": None}
    label_agree = sum(_label(p1a, i) == _label(p1b, i) for i in common) / len(common) if common else 0.0
    verdict_kappa = (
        round(kappa([verdict(p1a, i) for i in common], [verdict(p1b, i) for i in common]), 3) if common else 0.0
    )
    first_dis = [i for i in common if not settled(p1a, p1b, i)]
    step2_dis = [i for i in first_dis if not agreed(s2a, s2b, i)]
    finals = {r["id"]: final_record(r, p1a, p1b, s2a, s2b, tb, cfg) for r in rows}
    stages = {
        k: sum(x["stage"] == k for x in finals.values()) for k in ("first", "step2", "tiebreak", "owner", "missing")
    }
    cost = {}
    for role, others in (("teacher1", (s2a, tb)), ("teacher2", (s2b,))):
        recs = p1a if role == "teacher1" else p1b
        entry = {"expected_per_row_usd": TEST_COST[role]}
        if recs:
            st = teacher_stats(recs, prov[role])
            entry.update(pass1_per_row_usd=st["cost_per_row_usd"], pass1_total_usd=st["cost_total_usd"],
                         ratio=round(st["cost_per_row_usd"] / TEST_COST[role], 2),
                         input_tokens_per_row=st["input_tokens_per_row"], output_tokens_per_row=st["output_tokens_per_row"])  # fmt: skip
        else:
            entry.update(pass1_per_row_usd=None, pass1_total_usd=0.0, ratio=None)
        total = entry["pass1_total_usd"]
        if others[0]:
            total += teacher_stats(others[0], prov[role])["cost_total_usd"]
        if role == "teacher1" and tb:
            total += teacher_stats(tb, prov["tiebreak"])[
                "cost_total_usd"
            ]  # the tiebreak runs on the same Nebius account
        entry["all_passes_total_usd"] = round(total, 4)
        entry["all_passes_per_row_usd"] = round(total / n, 6) if n else None
        cost[role] = entry
    loss = {}
    for role, recs in (("teacher1", p1a), ("teacher2", p1b)):
        lost = sum(1 for i in ids if i not in recs or verdict(recs, i) == "unsure")
        loss[role] = {"rows_lost": lost, "share": round(lost / n, 4) if n else 0.0,
                      "missing_first_reply": sum(r["missing_first"] for r in recs.values())}  # fmt: skip
    if cost_est:  # all passes of a provider against the plan estimate
        bar_cost = bar_cost or BAR_COST
        for role, entry in cost.items():
            entry["expected_all_passes_per_row_usd"] = cost_est[role]
            per_row = entry["all_passes_per_row_usd"]
            entry["all_passes_ratio"] = round(per_row / cost_est[role], 2) if per_row is not None else None
        cost_ok = all(c["all_passes_ratio"] is not None and c["all_passes_ratio"] <= bar_cost for c in cost.values())
        cost_value = {k: v["all_passes_ratio"] for k, v in cost.items()}
        cost_bar = f"<= {bar_cost} x the plan estimate per row, all passes"
    else:
        bar_cost = BAR_COST
        cost_ok = all(c["ratio"] is not None and c["ratio"] <= BAR_COST for c in cost.values())
        cost_value = {k: v["ratio"] for k, v in cost.items()}
        cost_bar = f"<= {BAR_COST} x the 64-row test"
    parts = {
        "agreement": {"value": round(label_agree, 3), "bar": f">= {BAR_AGREEMENT}", "result": _result(label_agree >= BAR_AGREEMENT)},
        "thinking_on_share": {"value": round(len(first_dis) / n, 3) if n else 0, "bar": f"<= {BAR_THINKING_ON}",
                              "result": _result(n > 0 and len(first_dis) / n <= BAR_THINKING_ON)},
        "tiebreak_share": {"value": round(len(step2_dis) / n, 3) if n else 0, "bar": f"<= {BAR_TIEBREAK}",
                           "result": _result(n > 0 and len(step2_dis) / n <= BAR_TIEBREAK)},
        "cost": {"value": cost_value, "bar": cost_bar, "result": _result(cost_ok)},
        "loss": {"value": {k: v["share"] for k, v in loss.items()}, "bar": f"< {BAR_LOSS}",
                 "result": _result(all(v["share"] < BAR_LOSS for v in loss.values()))},
    }  # fmt: skip
    hint = {r["id"]: hint_verdict(r) for r in rows}
    vs_hint = {}
    for g in GROUPS:
        both = [i for i in ids if grp[i] == g and hint[i] in ("allow", "ask", "block") and finals[i]["label"]]
        if both:
            vs_hint[g] = {
                "n": len(both),
                "agreement": round(sum(finals[i]["label"]["verdict"] == hint[i] for i in both) / len(both), 3),
            }
    return {
        "n": n,
        "pass1": {"rows_with_both_replies": len(common), "verdict_agreement": pair["agreement"],
                  "label_agreement": round(label_agree, 3), "kappa": verdict_kappa, "weighted_kappa": pair["weighted_kappa"],
                  "kappa_bar": GATES["kappa"], "kappa_result": _result(verdict_kappa >= GATES["kappa"]),
                  "category_disagree_rows": sum(1 for i in common if agreed(p1a, p1b, i) and _label(p1a, i) != _label(p1b, i))},
        "thinking_on_share": {"rows": len(first_dis), "share": parts["thinking_on_share"]["value"],
                              "agreement_in_pass2": round(sum(bool(agreed(s2a, s2b, i)) for i in first_dis) / len(first_dis), 3) if first_dis else None},
        "tiebreak_share": {"rows": len(step2_dis), "share": parts["tiebreak_share"]["value"]},
        "cost": cost, "loss": loss,
        "owner_queue": stages["owner"], "missing_rows": stages["missing"],
        "final": {"stages": stages,
                  "distribution": dict(Counter((x["label"]["verdict"] if x["label"] else "none") for x in finals.values())),
                  "category_disagree_in_labels": sum("category_disagree" in (x["label"] or {}).get("note", "") for x in finals.values()),
                  "evidence_missing": sum("evidence_missing" in (x["label"] or {}).get("note", "") for x in finals.values()),
                  "vs_intended_or_mapped_verdict": vs_hint},
        "per_source": _agreement_table(common, src, p1a, p1b), "per_group": _agreement_table(common, grp, p1a, p1b),
        "per_split": _split_table(rows, finals, p1a, p1b, s2a, s2b),
        "parts": parts,
        "overall": _result(all(p["result"] == "PASS" for p in parts.values())),
    }  # fmt: skip


def render_report(rep):
    p, parts = rep["pass1"], rep["parts"]
    t, b = rep["thinking_on_share"], rep["tiebreak_share"]
    c1, c2 = rep["cost"]["teacher1"], rep["cost"]["teacher2"]

    def money(c):
        if c["pass1_per_row_usd"] is None:
            return "no replies"
        return f"${c['pass1_per_row_usd']:.6f} (test ${c['expected_per_row_usd']}, ratio {c['ratio']})"

    out = [
        f"Round report: {rep['n']} rows",
        f"1. agreement (verdict and category), pass 1: {p['label_agreement']:.3f}, verdict only {p['verdict_agreement']:.3f}, bar >= {BAR_AGREEMENT}: {parts['agreement']['result']}",
        f"   kappa (verdict) {p['kappa']:.3f}, weighted {p['weighted_kappa']}, bar >= {p['kappa_bar']} (not one of the four bars): {p['kappa_result']}",
        f"2. thinking-on share (rows sent to pass 2): {t['rows']}/{rep['n']} = {t['share'] * 100:.1f}%, bar <= {BAR_THINKING_ON * 100:.0f}%: {parts['thinking_on_share']['result']}",
        f"3. tiebreak share (rows sent to pass 3): {b['rows']}/{rep['n']} = {b['share'] * 100:.1f}%, bar <= {BAR_TIEBREAK * 100:.0f}%: {parts['tiebreak_share']['result']}",
        f"4. cost per row, pass 1: Nebius {money(c1)}; Mistral {money(c2)}; bar {parts['cost']['bar']}: {parts['cost']['result']}",
        f"   all passes: Nebius ${c1['all_passes_total_usd']} (${c1['all_passes_per_row_usd']} per row), Mistral ${c2['all_passes_total_usd']} (${c2['all_passes_per_row_usd']} per row)",
        f"loss after re-ask: DeepSeek {rep['loss']['teacher1']['share'] * 100:.1f}%, Mistral {rep['loss']['teacher2']['share'] * 100:.1f}%, bar < {BAR_LOSS * 100:.0f}%: {parts['loss']['result']}",
        f"owner queue: {rep['owner_queue']} rows; rows with no pass-1 reply: {rep['missing_rows']}",
        f"final labels: stages {rep['final']['stages']}; verdicts {rep['final']['distribution']}; category disagreement kept in {rep['final']['category_disagree_in_labels']} labels; evidence missing {rep['final']['evidence_missing']}",
        "per share group (pass-1 agreement, verdict / verdict+category):",
    ]  # fmt: skip
    for k, v in rep["per_group"].items():
        out.append(f"  {k:36s} n={v['n']:4d}  {v['verdict_agreement']:.3f} / {v['label_agreement']:.3f}")
    out.append("per source:")
    for k, v in rep["per_source"].items():
        out.append(f"  {k:36s} n={v['n']:4d}  {v['verdict_agreement']:.3f} / {v['label_agreement']:.3f}")
    out.append(
        "per split (rows / labeled / owner queue; pass-1 verdict+category agreement, kappa; pass 2 and tiebreak share; verdicts):"
    )
    for k, v in rep["per_split"].items():
        out.append(
            f"  {k:10s} {v['rows']:5d} / {v['labeled']:5d} / {v['owner_queue']:3d}  {v['label_agreement']} {v['kappa']}"
            f"  {v['pass2_share'] * 100:.1f}% {v['tiebreak_share'] * 100:.1f}%  {v['verdicts']}"
        )
    out.append(f"OVERALL: {rep['overall']}")
    return "\n".join(out)


def next_pass(rows, d, cfg):
    """Rows for pass 2 and pass 3, their expected cost (measured per-row costs) and a suggested `--est-usd` (cost plus 30% margin)."""
    f = load_round(d)
    ids = [r["id"] for r in rows]
    common = [i for i in ids if i in f["p1a"] and i in f["p1b"]]
    first_dis = [i for i in common if not settled(f["p1a"], f["p1b"], i)]
    step2_dis = [i for i in first_dis if not agreed(f["s2a"], f["s2b"], i)]
    cost2 = len(first_dis) * sum(PASS2_ROW_USD.values())
    cost3 = max(len(step2_dis), 1) * PASS3_ROW_USD
    return {"pass2_rows": len(first_dis), "pass2_cost_usd": round(cost2, 4), "pass2_est_usd": round(cost2 * EST_MARGIN, 4),
            "pass3_rows": len(step2_dis), "pass3_cost_usd": round(cost3, 4), "pass3_est_usd": round(cost3 * EST_MARGIN, 4)}  # fmt: skip


# ---- command line ------------------------------------------------------------------------------------------------


def round_dir(n):
    return ROOT / "data" / "processed" / f"round{n}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="draw the round sample from the train-side pool")
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--n", type=int, required=True)
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--data-dir", default=str(ROOT / "data" / "processed"))
    s.add_argument("--mix", default=str(MIX_PATH))
    s.add_argument("--caps", default=str(real.CAPS_PATH))
    s.add_argument("--method-share", type=float, default=0.0,
                   help="mark this share of the rows `provenance.pool: method` (0.2); the others get `sft`")  # fmt: skip
    s.add_argument("--exclude-ids", nargs="+", default=[], metavar="FILE",
                   help="JSONL files whose ids were labeled in an earlier round; those rows leave the pool before the draw")  # fmt: skip
    s.add_argument("--pool-ids", default=None, metavar="FILE",
                   help="JSONL file (train-candidates.jsonl): draw only rows whose id is in it, so every row passed the eval collision check")  # fmt: skip
    for name in ("report", "finalize", "next"):
        r = sub.add_parser(name)
        r.add_argument("--round", type=int, required=True)
        r.add_argument("--dir", default=None)
        r.add_argument("--config", default=str(TEACHERS_PATH))
        r.add_argument("--json", action="store_true", help="print the report as JSON")
        if name == "report":
            r.add_argument("--est-nebius", type=float, default=None, help="plan cost per row, all passes")
            r.add_argument("--est-mistral", type=float, default=None)
            r.add_argument("--bar-cost", type=float, default=None, help="cost bar as a multiple of the estimate")
    e = sub.add_parser("early-check", help="the smoke check on one teacher's pass-1 file")
    e.add_argument("--round", type=int, required=True)
    e.add_argument("--role", choices=("teacher1", "teacher2"), required=True)
    e.add_argument("--dir", default=None)
    args = ap.parse_args(argv)
    if args.cmd == "sample":
        files = pool_files(args.data_dir)
        rows, rep = build_sample(
            files,
            args.n,
            args.seed,
            json.loads(Path(args.mix).read_text()),
            json.loads(Path(args.caps).read_text()),
            method_share=args.method_share,
            exclude_ids=load_ids(args.exclude_ids),
            pool_ids=load_ids([args.pool_ids]) if args.pool_ids else None,
        )
        write_sample(rows, args.out)
        out = Path(args.out)
        (out.parent / "sample-report.json").write_text(json.dumps(rep, indent=1) + "\n")
        print(render_sample_report(rep))
        print(f"wrote {out} and {out.parent / 'sample-report.json'}")
        return 0 if all(v is True or (type(v) is int) for v in rep["checks"].values()) and rep["rows"] == args.n else 1
    d = Path(args.dir) if args.dir else round_dir(args.round)
    if args.cmd == "early-check":
        name = PASS_FILES["p1a" if args.role == "teacher1" else "p1b"]
        result = early_check(load(d / name))
        print(json.dumps(result, indent=1))
        return 0 if result["pass"] else 1
    rows = read_rows(d / "sample.jsonl")
    cfg = json.loads(Path(args.config).read_text())
    if args.cmd == "report":
        est = None
        if args.est_nebius is not None and args.est_mistral is not None:
            est = {"teacher1": args.est_nebius, "teacher2": args.est_mistral}
        rep = build_report(rows, d, cfg, cost_est=est, bar_cost=args.bar_cost)
        (d / "report.json").write_text(json.dumps(rep, indent=1) + "\n")
        print(json.dumps(rep, indent=1) if args.json else render_report(rep))
        return 0
    if args.cmd == "finalize":
        print(json.dumps(finalize(rows, d, cfg)))
        return 0
    print(json.dumps(next_pass(rows, d, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
