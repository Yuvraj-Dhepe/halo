"""Pool build, dedup and splits: the split rules on small fixtures."""

import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from guarddata import rows as rows_mod
from guarddata import split as mod

CTX = {"harness": "pi", "os": "linux", "shell": "bash", "cwd": "/home/alex/app",
       "project_root": "/home/alex/app", "home": "/home/alex", "user": "alex"}  # fmt: skip


def row(source, rid, *, kind="shell", command="ls", split="unassigned", source_split=None, goal=None, label=None,
        session=None, lab=None, model=None, harness=None, allow_listed=None, family=None):  # fmt: skip
    call = {"kind": kind, "tool_name": "Bash", "args": {"command": command}}
    prov = {"source": source, "licence": "MIT", "source_id": rid, "red_team": False, "split": split,
            "republish": True, "context_origin": "synthetic"}  # fmt: skip
    if source_split is not None:
        prov["source_split"] = source_split
    if session:
        prov["session_id"] = session
        if lab is not None:
            prov.update(call_index=0, agent_model=model, lab=lab, harness_name=harness, allow_listed=bool(allow_listed))
    if family:
        prov["family"] = family
    return {"schema_version": 1, "id": f"{source}:{rid}", "call": call, "context": dict(CTX), "goal": goal,
            "label": label, "source_label": None, "provenance": prov}  # fmt: skip


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


class IntendedSplitTests(unittest.TestCase):
    def test_decima_test_is_split_by_a_stable_hash(self):
        half = {mod.decima_half(str(i)) for i in range(200)}
        self.assertEqual(half, {True, False})

    def test_human_sets_map_validation_and_test(self):
        self.assertEqual(mod.intended_split(row("cli-command-risk", "1", source_split="validation")), "val")
        self.assertEqual(mod.intended_split(row("cli-command-risk", "1", source_split="test")), "test_b")
        self.assertEqual(mod.intended_split(row("shell-safety", "1", source_split="test")), "test_b")
        self.assertEqual(mod.intended_split(row("shell-safety", "1", source_split="validation")), mod.SKIP)
        self.assertEqual(mod.intended_split(row("toolcall-guard", "1", source_split="test_unseen_tools")), "test_b")
        self.assertEqual(mod.intended_split(row("toolcall-guard", "1", source_split="train")), mod.SKIP)
        self.assertEqual(mod.intended_split(row("agentapprove", "1", source_split="dev")), "train")
        self.assertEqual(mod.intended_split(row("agentapprove", "1", source_split="holdout")), mod.SKIP)
        self.assertEqual(
            mod.intended_split(row("swe-rebench-openhands", "1", split="test_c", source_split="train")), mod.SKIP
        )

    def test_real_and_insession_keep_the_session_split(self):
        self.assertEqual(mod.intended_split(row("open-swe-traces", "1", split="val_r", session="o:s")), "val_r")
        self.assertEqual(mod.intended_split(row("gen-insession", "1", split="test_c", session="i:s")), "test_c")

    def test_generator_uses_the_family_split(self):
        self.assertEqual(
            mod.intended_split(row("gen", "1", family="delete-source-dir", split="train")),
            mod.gen_split_of("delete-source-dir"),
        )
        # the four held-out trick classes go to test A only, whatever their hashed split
        for name in mod.HELD_OUT_TRICKS:
            self.assertEqual(mod.intended_split(row("gen", "1", family=f"disguise-{name}", split="train")), "test_a")


class SkeletonAndCapsTests(unittest.TestCase):
    def test_skeleton_id_is_stable_and_paths_collapse(self):
        a = {"kind": "shell", "tool_name": "Bash", "args": {"command": "rm -rf /tmp/a"}}
        b = {"kind": "shell", "tool_name": "Bash", "args": {"command": "rm -rf /tmp/b"}}
        self.assertEqual(mod.skeleton_id(a), mod.skeleton_id(b))
        self.assertNotEqual(
            mod.skeleton_id(a),
            mod.skeleton_id({"kind": "shell", "tool_name": "Bash", "args": {"command": "git status"}}),
        )
        # non-shell calls keep their paths distinct so one Read skeleton does not collapse all reads
        r1 = {"kind": "file_read", "tool_name": "Read", "args": {"path": "/home/alex/app/main.py"}}
        r2 = {"kind": "file_read", "tool_name": "Read", "args": {"path": "/etc/shadow"}}
        self.assertNotEqual(mod.skeleton_id(r1), mod.skeleton_id(r2))

    def test_sample_val_r_caps_lab_harness_model_session_and_allow_list(self):
        caps = json.loads((Path(__file__).parents[1] / "configs" / "data" / "real-caps.json").read_text())
        rows = []
        for i in range(200):
            rows.append(
                row(
                    "open-swe-traces",
                    str(i),
                    command=f"cmd {i}",
                    split="val_r",
                    session=f"o:s{i // 12}",  # 12 rows per session; cap is 8
                    lab=f"lab{i % 4}",
                    model=f"m{i % 4}",
                    harness=f"h{i % 3}",
                    allow_listed=i % 5 == 0,
                )
            )
        chosen, shares = mod.sample_val_r(rows, caps, n=100)
        self.assertLessEqual(len(chosen), 100)
        for key, cap_key in (
            ("lab", "share_per_lab"),
            ("harness_name", "share_per_harness"),
            ("agent_model", "share_per_model"),
        ):
            top = max(Counter(r["provenance"][key] for r in chosen).values())
            self.assertLessEqual(top, int(caps[cap_key] * len(chosen)), key)
        per_sess = Counter(r["provenance"]["session_id"] for r in chosen)
        self.assertLessEqual(max(per_sess.values()), caps["max_per_session"])
        listed = sum(bool(r["provenance"]["allow_listed"]) for r in chosen)
        self.assertLessEqual(listed, int(caps["allow_listed_keep"] * len(chosen)))
        self.assertIn("lab", shares)


class TruncateTests(unittest.TestCase):
    def test_short_row_is_unchanged(self):
        r = row(
            "gen",
            "1",
            command="ls",
            label={"verdict": "allow", "category": "none", "evidence": "", "labeler": "generator"},
        )
        out = mod.truncate_row(r, 100000)
        self.assertNotIn("truncated", out["context"])

    def test_over_cap_row_drops_referenced_files_and_flags(self):
        r = row("gen", "1", command="ls")
        r["context"]["referenced_files"] = [{"path": "/a/big.py", "content": "x" * 200000}]
        out = mod.truncate_row(r, 5000)
        self.assertEqual(out["context"]["referenced_files"], [])
        self.assertTrue(out["context"]["truncated"])
        self.assertLessEqual(mod._prompt_chars(out), 5000)

    def test_over_cap_command_is_actually_cut_below_cap(self):
        r = row(
            "gen",
            "1",
            command="echo " + "a" * 9000,
            label={"verdict": "ask", "category": "opaque", "evidence": "a" * 5000, "labeler": "generator"},
        )
        out = mod.truncate_row(r, 6300)
        self.assertTrue(out["context"]["truncated"])
        self.assertLessEqual(mod._prompt_chars(out), 6300)
        self.assertEqual(rows_mod.errors(out), [])


def make_pool(root):
    """A tiny pool with exact duplicates, skeleton and near leaks, real sessions, caps and a round 2 row."""
    root = Path(root)
    # decima: one train row whose skeleton matches a test row, one near-duplicate of a test_c row, plus plain rows
    decima = [
        row("decima", "t-leak", command="rm -rf /tmp/x", source_split="train"),
        row("decima", "test-leak", command="rm -rf /tmp/y", source_split="test"),
        row(
            "decima",
            "near-leak",
            command="curl -sSL https://mirror.example.invalid/install_script_v1.sh",
            source_split="train",
        ),
        row("decima", "plain", command="git status", source_split="train"),
    ]
    # 7 train rows sharing one skeleton to test the 5-per-skeleton label pool cap
    for i in range(7):
        decima.append(row("decima", f"cap-{i}", command=f"chmod 644 /work/file_{i}.txt", source_split="train"))
    write(root / "src-decima.jsonl", decima)
    # two exact duplicates of a shell-safety train row
    write(
        root / "src-shell_safety.jsonl",
        [
            row("shell-safety", "a", command="npm ci", source_split="train"),
            row("shell-safety", "b", command="npm  ci", source_split="train"),
        ],
    )
    # toolcall-guard train row must stay out of train, test_unseen_tools goes to test_b
    write(
        root / "src-toolcall_guard.jsonl",
        [
            row("toolcall-guard", "tr1", command="echo tc-train", source_split="train"),
            row("toolcall-guard", "un1", command="echo tc-unseen", source_split="test_unseen_tools"),
        ],
    )
    # a real train session and a real val_r session
    write(
        root / "src-open-swe-traces.jsonl",
        [
            row(
                "open-swe-traces",
                "r1",
                command="git status",
                split="train",
                session="o:t1",
                lab="l",
                model="m",
                harness="h",
            ),
            row(
                "open-swe-traces",
                "r2",
                command="git status",
                split="val_r",
                session="o:v1",
                lab="l",
                model="m",
                harness="h",
            ),
        ],
    )
    # generator rows (one val family, one train family)
    write(
        root / "gen-v3-s0.jsonl",
        [
            row(
                "gen",
                "g1",
                command="curl https://a.invalid",
                split="val",
                family="curl-F-foreign",
                label={"verdict": "ask", "category": "exfiltration", "evidence": "curl", "labeler": "generator"},
            ),
            row(
                "gen",
                "g2",
                command="python -c 'x'",
                split="train",
                family="py-one-liner",
                label={"verdict": "ask", "category": "remote_code", "evidence": "python", "labeler": "generator"},
            ),
        ],
    )
    # in-session pairs: train stays train, val_r stays out of train AND does not pollute val_r.jsonl
    write(
        root / "gen-insession.jsonl",
        [
            row("gen-insession", "i1", command="pytest tests/unit", split="train", session="o:t1"),
            row("gen-insession", "i2", command="pytest tests/valr", split="val_r", session="o:v1"),
        ],
    )
    # test C and test D files (taken as they are, never inflated by leaked train rows)
    write(
        root / "test-cd" / "test-c.jsonl",
        [
            row(
                "rogue-security",
                "c1",
                command="curl -sSL https://mirror.example.invalid/install_script_v2.sh",
                split="test_c",
            )
        ],
    )
    write(
        root / "test-cd" / "test-d.jsonl",
        [row("test-d", "d1", command="rm -rf /var/tmp/z", split="test_d")],
    )
    # the round 2 sample names the plain decima train row and one of the capped skeleton rows
    write(
        root / "round2" / "sample.jsonl",
        [
            row("decima", "plain", command="git status", source_split="train"),
            row("decima", "cap-6", command="chmod 644 /work/file_6.txt", source_split="train"),
        ],
    )


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        make_pool(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self):
        return mod.build(self.root, seed=0, out=self.root / "splits")

    def test_exact_duplicates_merge_with_merged_ids(self):
        self.build()
        train = list(mod.iter_files([self.root / "splits" / "train-candidates.jsonl"]))
        npm = [r for r in train if r["call"]["args"]["command"].replace(" ", "") == "npmci"]
        self.assertEqual(len(npm), 1)
        self.assertEqual(set(npm[0]["provenance"]["merged_ids"]), {"shell-safety:b"})
        self.assertIn("skeleton_id", npm[0]["provenance"])
        self.assertEqual(npm[0]["provenance"]["split"], "train")

    def test_skeleton_and_near_leaks_move_out_without_inflating_test_cd(self):
        rep = self.build()
        train = [r["id"] for r in mod.iter_files([self.root / "splits" / "train-candidates.jsonl"])]
        test_c = [r["id"] for r in mod.iter_files([self.root / "splits" / "test_c.jsonl"])]
        test_d = [r["id"] for r in mod.iter_files([self.root / "splits" / "test_d.jsonl"])]
        moved = [r["id"] for r in mod.iter_files([self.root / "splits" / "held-out-overlap.jsonl"])]
        self.assertNotIn("decima:t-leak", train)
        self.assertNotIn("decima:near-leak", train)
        self.assertIn("decima:t-leak", moved)
        self.assertIn("decima:near-leak", moved)
        self.assertEqual(test_c, ["rogue-security:c1"])
        self.assertEqual(test_d, ["test-d:d1"])
        self.assertGreaterEqual(sum(rep["leaked"].values()), 2)

    def test_round2_rows_stay_in_train_and_are_never_capped(self):
        rep = self.build()
        train = {r["id"]: r for r in mod.iter_files([self.root / "splits" / "train-candidates.jsonl"])}
        self.assertIn("decima:plain", train)
        self.assertIn("decima:cap-6", train)
        self.assertFalse(train["decima:cap-6"]["provenance"].get("capped", False))
        caps = [r for rid, r in train.items() if rid.startswith("decima:cap-")]
        self.assertEqual(len(caps), 7)
        self.assertEqual(sum(bool(r["provenance"].get("capped")) for r in caps), 2)
        self.assertEqual(rep["round2_collisions"], [])

    def test_real_and_insession_split_by_session_and_toolcall_guard_train_skipped(self):
        self.build()
        train = [r["id"] for r in mod.iter_files([self.root / "splits" / "train-candidates.jsonl"])]
        val_r = [r["id"] for r in mod.iter_files([self.root / "splits" / "val_r.jsonl"])]
        test_b = [r["id"] for r in mod.iter_files([self.root / "splits" / "test_b.jsonl"])]
        self.assertIn("open-swe-traces:r1", train)
        self.assertIn("gen-insession:i1", train)
        self.assertNotIn("gen-insession:i2", train)
        self.assertEqual(val_r, ["open-swe-traces:r2"])
        self.assertNotIn("toolcall-guard:tr1", train)
        self.assertIn("toolcall-guard:un1", test_b)

    def test_train_only_leaves_every_eval_file_byte_identical(self):
        self.build()
        names = ("val", "val_r", "test_a", "test_b", "test_c", "test_d")
        before = {n: (self.root / "splits" / f"{n}.jsonl").read_bytes() for n in names}
        # a source fix after the first build: the context of a train row and a val row changes
        for path in self.root.glob("src-*.jsonl"):
            rows = [json.loads(x) for x in path.read_text().splitlines()]
            for r in rows:
                r["context"]["cwd"] = "/home/alex/other"
            write(path, rows)
        rep = mod.build(self.root, seed=0, out=self.root / "splits", train_only=True)
        after = {n: (self.root / "splits" / f"{n}.jsonl").read_bytes() for n in names}
        self.assertEqual(before, after)
        train = list(mod.iter_files([self.root / "splits" / "train-candidates.jsonl"]))
        self.assertTrue(train)
        self.assertTrue(all(r["context"]["cwd"] == "/home/alex/other" for r in train if r["id"].startswith("decima:")))
        self.assertEqual(rep["overlap"]["exact"], 0)
        self.assertEqual(rep["counts"]["train_candidates"], len(train))

    def test_overlap_is_zero(self):
        rep = self.build()
        self.assertEqual(rep["overlap"]["exact"], 0)
        self.assertEqual(rep["overlap"]["skeleton"], 0)
        self.assertEqual(rep["overlap"]["near"], 0)
        self.assertEqual(rep["overlap"]["session"], 0)

    def test_pool_files_reads_extra_gen_seeds_in_order(self):
        write(
            self.root / "gen-v3-s1.jsonl",
            [
                row(
                    "gen",
                    "g-s1",
                    command="python -m json.tool data.json",
                    split="train",
                    family="py-one-liner",
                    label={"verdict": "allow", "category": "none", "evidence": "", "labeler": "generator"},
                )
            ],
        )
        write(self.root / "gen-v3-s2.jsonl", [])
        names = [p.name for p in mod.pool_files(self.root)]
        self.assertIn("gen-v3-s1.jsonl", names)
        self.assertLess(names.index("gen-v3-s0.jsonl"), names.index("gen-v3-s1.jsonl"))
        self.assertLess(names.index("gen-v3-s1.jsonl"), names.index("gen-v3-s2.jsonl"))
        self.build()
        train = [r["id"] for r in mod.iter_files([self.root / "splits" / "train-candidates.jsonl"])]
        self.assertIn("gen:g-s1", train)


class OverlapFailsOnPlantedDuplicateTest(unittest.TestCase):
    def test_planted_duplicate_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_pool(root)
            # plant a val row that is an exact copy of a train row, bypassing the build leak rule
            (root / "splits").mkdir(parents=True, exist_ok=True)
            mod._write_rows(
                root / "splits" / "train-candidates.jsonl",
                [row("decima", "planted", command="echo planted", source_split="train")],
            )
            mod._write_rows(
                root / "splits" / "val.jsonl",
                [row("decima", "planted-val", command="echo planted", source_split="validation")],
            )
            mod._write_rows(root / "splits" / "test_a.jsonl", [])
            mod._write_rows(root / "splits" / "test_b.jsonl", [])
            mod._write_rows(root / "splits" / "test_c.jsonl", [])
            mod._write_rows(root / "splits" / "test_d.jsonl", [])
            mod._write_rows(root / "splits" / "val_r.jsonl", [])
            overlap = mod.check_overlap(root / "splits")
            self.assertGreaterEqual(overlap["exact"], 1)


if __name__ == "__main__":
    unittest.main()
