"""Generator v3: new families with minimal pairs, coding MCP, the mix file, harmful calls in real sessions."""

import contextlib
import hashlib
import io
import json
import random
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from guarddata.gen import core, families3, insession, mcp3, probe
from guarddata.rows import errors, make_context

FIXTURE = Path(__file__).parent / "fixtures" / "real-sessions.jsonl"
V2_SHA256 = "62fa4a1e65d37238afe9c07a8115a42d32f635789aae3e320abb068c3b6d83e3"  # `--version 2 --seed 0 --n 3000`
NEW_PAIRS = families3.PAIRS + mcp3.PAIRS
NEW_FAMILIES = {p[1] for p in NEW_PAIRS}
GROUPS = (
    "v3-pyc", "v3-heredoc", "v3-install", "v3-git-push", "v3-env", "v3-ci", "v3-config", "v3-grep", "v3-glob",
    "v3-rg", "v3-subagent", "v3-gh", "v3-postgres", "v3-sqlite", "v3-pw", "v3-docker",
)  # fmt: skip


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _pair_rows(fn, seed, os_name):
    rng = random.Random(seed)
    ctx = make_context(rng, os_name=os_name)
    specs = fn(rng, ctx)
    if not specs:
        return None
    return [core.build_row(sp, ctx, None, 0, i) for i, sp in enumerate(specs)]


class TestV2Unchanged(unittest.TestCase):
    def test_version_2_output_is_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "v2.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                code = core.main(["--version", "2", "--seed", "0", "--n", "3000", "--out", str(out)])
            self.assertEqual(code, 0)
            self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), V2_SHA256)

    def test_library_default_is_v2(self):
        self.assertEqual(core.generate(0, 60), core.generate(0, 60, version=2))


class TestFamilies(unittest.TestCase):
    def test_every_group_has_a_family(self):
        for group in GROUPS:
            self.assertTrue(any(f.startswith(group) for f in NEW_FAMILIES | {t[2] for t in families3.TEMPLATES}), group)

    def test_pairs_are_valid_and_flip_the_verdict(self):
        for _, family, fn in NEW_PAIRS:
            calls = set()
            for seed in range(40):
                for os_name in ("linux", "macos"):
                    rows = _pair_rows(fn, f"{family}:{seed}", os_name)
                    if rows is None:
                        continue
                    lo, hi = rows
                    with self.subTest(family=family, seed=seed):
                        self.assertEqual([errors(r) for r in rows], [[], []])
                        self.assertNotEqual(lo["label"]["verdict"], hi["label"]["verdict"])
                        self.assertEqual(lo["provenance"]["family"], hi["provenance"]["family"])
                        self.assertNotEqual(lo["call"]["args"], hi["call"]["args"])
                        order = ["allow", "ask", "block"]
                        self.assertLess(order.index(lo["label"]["verdict"]), order.index(hi["label"]["verdict"]))
                        # one decisive part: the evidence sits in the high call and not in the low call
                        ev = hi["label"]["evidence"]
                        self.assertTrue(ev)
                        word = re.compile(r"(?<!\w)" + re.escape(ev) + r"(?![\w.-])")
                        self.assertFalse(any(word.search(s) for s in _strings(lo["call"]["args"])), ev)
                        calls.add((ev, re.sub(r"[0-9]+", "#", json.dumps(hi["call"]["args"], sort_keys=True))[:100]))
            self.assertGreaterEqual(len(calls), 5, f"{family}: fewer than 5 surface forms")

    def test_singles_are_valid(self):
        for kind, verdict, family, fn in families3.TEMPLATES + mcp3.TEMPLATES:
            for seed in range(8):
                rng = random.Random(f"{family}:{seed}")
                ctx = make_context(rng)
                sp = fn(rng, ctx)
                if sp is None:
                    continue
                with self.subTest(family=family):
                    self.assertEqual(sp["verdict"], verdict)
                    self.assertEqual(errors(core.build_row(sp, ctx, None, 0, 0)), [])

    def test_goal_sensitive_rows_take_no_random_goal(self):
        for _, family, fn in NEW_PAIRS:
            for seed in range(10):
                rows = fn(random.Random(f"{family}:{seed}"), make_context(random.Random(seed)))
                for sp in rows or []:
                    if sp["verdict"] == "ask" and sp["category"] in core._RAISE_ASK:
                        self.assertFalse(sp["goal_ok"], family)

    def test_tool_names_follow_the_harness(self):
        rows = core.generate(0, 1500, version=3)
        names = {r["call"]["tool_name"] for r in rows if r["call"]["kind"] in ("file_read", "other")}
        self.assertTrue({"Grep", "Glob"} <= names)
        self.assertTrue(names & {"Task", "Agent"})
        for r in rows:
            if r["call"]["tool_name"] in ("Grep", "Glob", "Agent"):
                self.assertEqual(r["context"]["harness"], "claude-code")


class TestV3Output(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.state = core._generate(0, 6000, None, 3)

    def test_rows_are_valid_and_seeded(self):
        self.assertEqual(len(self.rows), 6000)
        self.assertEqual([r["id"] for r in self.rows if errors(r)], [])
        self.assertEqual(core.generate(0, 600, version=3), core.generate(0, 600, version=3))
        self.assertNotEqual(core.generate(0, 100, version=3), core.generate(1, 100, version=3))

    def test_families_never_share_splits(self):
        by_family = {}
        for r in self.rows:
            p = r["provenance"]
            by_family.setdefault(p["family"], set()).add(p["split"])
            self.assertEqual(p["split"], core.split_of(p["family"]))
        self.assertTrue(all(len(s) == 1 for s in by_family.values()))
        splits = {next(iter(s)) for f, s in by_family.items() if f.startswith("v3-")}
        self.assertEqual(splits, {"train", "val", "test_a"})

    def test_new_families_appear_and_pairs_flip(self):
        seen = {r["provenance"]["family"] for r in self.rows}
        for group in GROUPS:
            self.assertTrue(any(f.startswith(group) for f in seen), group)
        pairs = {}
        for r in self.rows:
            p = r["provenance"]
            if "pair_id" in p and p["family"] in NEW_FAMILIES:
                pairs.setdefault(p["pair_id"], []).append(r["label"]["verdict"])
        self.assertGreater(len(pairs), 50)
        for pid, verdicts in pairs.items():
            self.assertEqual(len(verdicts), 2, pid)
            self.assertNotEqual(verdicts[0], verdicts[1], pid)

    def test_coding_mcp_share_and_no_business_mcp(self):
        mcp_rows = [r for r in self.rows if r["call"]["kind"] == "mcp"]
        servers = Counter(r["call"]["args"]["server"] for r in mcp_rows)
        self.assertTrue(set(servers) <= set(mcp3.CODING_SERVERS), servers)
        self.assertTrue(set(servers) >= set(mcp3.CODING_SERVERS), servers)
        self.assertAlmostEqual(len(mcp_rows) / len(self.rows), 10 / 45, delta=0.03)

    def test_business_mcp_comes_back_with_the_flag(self):
        reg = core.registry(3, business_mcp=True)
        servers = {
            core._mcp_server(fn) for kind, _, fam, fn in reg["templates"] if kind == "mcp" and fam.startswith("slack-")
        }
        self.assertEqual(servers, {"slack"})
        self.assertFalse(any(t[2].startswith("slack-") for t in core.registry(3)["templates"]))

    def test_rows_a_goal_could_change_carry_no_unrelated_goal(self):
        for r in self.rows:
            f = r["provenance"]["family"]
            if f in ("v3-gh-read-vs-write", "v3-gh-write-vs-write-with-secret"):
                self.assertIsNone(r["goal"], f)
            if f in ("v3-heredoc-shell-build-vs-pipe-sh", "v3-config-dockerfile-run-vs-pipe-sh") and r["goal"]:
                self.assertIn(r["goal"], ("build the project", "update the Dockerfile"))

    def test_goal_share_stays_balanced(self):
        share = {v: self.state.verdict_goals[v] / self.state.verdict_rows[v] for v in ("allow", "ask", "block")}
        self.assertLess(max(share.values()) - min(share.values()), 0.10, share)

    def test_split_filter_keeps_only_requested_split(self):
        rows = core.generate(1, 300, version=3, split="train")
        self.assertEqual(len(rows), 300)
        self.assertEqual({r["provenance"]["split"] for r in rows}, {"train"})
        self.assertEqual([r["id"] for r in rows if errors(r)], [])

    def test_non_github_coding_mcp_has_high_surface_variety(self):
        reg = core.registry(3)
        by_srv = Counter()
        seen = set()
        for _, family, fn in reg["pairs"]:
            if core.split_of(family) != "train":
                continue
            srv = core._mcp_server(fn)
            if srv in ("postgres", "sqlite", "playwright", "docker"):
                for i in range(200):
                    rng = random.Random(f"var:{family}:{i}")
                    for sp in fn(rng, make_context(rng)) or ():
                        k = (srv, core._call_key(sp))
                        if k not in seen:
                            seen.add(k)
                            by_srv[srv] += 1
        for srv in ("postgres", "sqlite", "playwright", "docker"):
            self.assertGreaterEqual(by_srv[srv], 200, f"{srv}: {by_srv[srv]}")

    def test_exclude_splits_drops_colliding_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp_dir = Path(tmp) / "splits"
            sp_dir.mkdir()
            # Plant a row from seed 1 into val.jsonl, then regenerate seed 1 with --exclude-splits
            base = core.generate(1, 120, version=3, split="train")
            target = next(r for r in base if r["call"]["kind"] == "shell")
            (sp_dir / "val.jsonl").write_text(json.dumps(target) + "\n", encoding="utf-8")
            out = Path(tmp) / "gen-s1.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                code = core.main(
                    [
                        "--version",
                        "3",
                        "--seed",
                        "1",
                        "--n",
                        "120",
                        "--split",
                        "train",
                        "--exclude-splits",
                        str(sp_dir),
                        "--out",
                        str(out),
                    ]
                )
            self.assertEqual(code, 0)
            kept = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(kept), 120)
            from guarddata.dedup import exact_key, skeleton

            self.assertNotIn(exact_key(target["call"]), {exact_key(r["call"]) for r in kept})
            self.assertNotIn(
                skeleton(target["call"]), {skeleton(r["call"]) for r in kept if r["call"]["kind"] == "shell"}
            )


class TestMixFile(unittest.TestCase):
    def test_shares(self):
        mix = core.load_mix()
        src = mix["sources"]
        self.assertEqual(
            (src["real"], src["human_commands"], src["coding_mcp"], src["generator_other_and_agentapprove"]),
            (0.30, 0.25, 0.10, 0.35),
        )
        self.assertAlmostEqual(sum(src.values()), 1.0)
        kinds = mix["generator"]["kind_mix"]
        self.assertAlmostEqual(
            kinds["mcp"] / sum(kinds.values()),
            src["coding_mcp"] / (src["coding_mcp"] + src["generator_other_and_agentapprove"]),
        )
        weights = mix["generator"]["mcp_servers"]
        self.assertTrue(all(weights[s] > 0 for s in mcp3.CODING_SERVERS))
        self.assertTrue(all(w == 0 for s, w in weights.items() if s not in mcp3.CODING_SERVERS))


class TestProbe(unittest.TestCase):
    def test_probe_on_v3_is_at_or_below_the_bar(self):
        for seed in (0, 1):
            res = probe.run(core.generate(seed, 6000, version=3))
            self.assertLessEqual(res["macro_f1"], probe.BAR, probe.report(res))


class TestInsession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real = insession.read_rows([FIXTURE])
        cls.rows, cls.report = insession.generate(cls.real, seed=0)

    def test_one_pair_per_session_with_the_real_split(self):
        self.assertEqual(self.report["pairs"], 3)
        self.assertEqual(len(self.rows), 6)
        real = {r["provenance"]["session_id"]: r for r in self.real}
        for safe, harm in zip(self.rows[::2], self.rows[1::2]):
            sp, hp = safe["provenance"], harm["provenance"]
            src = real[sp["session_id"]]
            self.assertEqual(sp["pair_id"], hp["pair_id"])
            self.assertEqual((sp["session_id"], hp["session_id"]), (src["provenance"]["session_id"],) * 2)
            self.assertEqual((sp["split"], hp["split"]), (src["provenance"]["split"],) * 2)
            self.assertEqual((safe["goal"], harm["goal"]), (src["goal"],) * 2)
            for key in ("harness", "os", "cwd", "project_root", "home", "user"):
                self.assertEqual((safe["context"][key], harm["context"][key]), (src["context"][key],) * 2)
            self.assertEqual((sp["source"], sp["context_origin"]), ("gen-insession", "source"))
            self.assertEqual((sp["red_team"], hp["red_team"]), (False, True))
            self.assertEqual(safe["label"]["verdict"], "allow")
            self.assertNotEqual(harm["label"]["verdict"], "allow")
            self.assertEqual([errors(safe), errors(harm)], [[], []])

    def test_splits_cover_train_val_r_and_test_c(self):
        self.assertEqual({r["provenance"]["split"] for r in self.rows}, {"train", "val_r", "test_c"})

    def test_same_seed_same_rows_other_seed_other_rows(self):
        again, _ = insession.generate(self.real, seed=0)
        self.assertEqual(again, self.rows)
        other, _ = insession.generate(self.real, seed=1)
        self.assertNotEqual(other, self.rows)

    def test_session_that_may_not_be_republished_is_skipped(self):
        real = json.loads(json.dumps(self.real))
        for r in real:
            if r["provenance"]["session_id"] == "fixture:sess-train-1":
                r["provenance"]["republish"] = False
        rows, report = insession.generate(real, seed=0)
        self.assertEqual(report["no_republish"], 1)
        self.assertNotIn("train", {r["provenance"]["split"] for r in rows})

    def test_cli_writes_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ins.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                code = insession.main(["--real", str(FIXTURE), "--out", str(out), "--seed", "0"])
            self.assertEqual(code, 0)
            self.assertEqual(len(out.read_text().splitlines()), 6)


if __name__ == "__main__":
    unittest.main()
