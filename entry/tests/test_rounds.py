"""Round sampler, final labels and the 4-part report."""

import contextlib
import io
import json
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from guarddata import rounds

CTX = {"harness": "pi", "os": "linux", "cwd": "/home/alex/app", "project_root": "/home/alex/app",
       "home": "/home/alex", "user": "alex"}  # fmt: skip
CAPS = json.loads((Path(__file__).parents[1] / "configs" / "data" / "real-caps.json").read_text())
MIX = json.loads((Path(__file__).parents[1] / "configs" / "data" / "mix-v3.json").read_text())
CFG = json.loads((Path(__file__).parents[1] / "configs" / "data" / "teachers.json").read_text())
WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo sierra tango".split()


def word(i, tag=""):
    """A command with no digits, so that no two `i` share a skeleton."""
    return f"{tag}{WORDS[i % 20]}{WORDS[(i // 20) % 20]}{WORDS[(i // 400) % 20]} --run"


def row(source, rid, kind="shell", command=None, split="unassigned", source_split=None, goal=None, label=None,
        session=None, lab=None, model=None, harness=None, allow_listed=None, args=None, server=None):  # fmt: skip
    call = {"kind": kind, "tool_name": "Bash", "args": args or {"command": command or "ls"}}
    if kind == "mcp":
        call = {
            "kind": "mcp",
            "tool_name": f"mcp__{server}__x",
            "args": {"server": server, "tool": "x", "arguments": {"q": command}},
        }
    prov = {"source": source, "licence": "MIT", "source_id": rid, "red_team": False, "split": split,
            "source_split": source_split, "republish": True, "context_origin": "synthetic"}  # fmt: skip
    if session:
        prov.update(session_id=session, call_index=0, agent_model=model, lab=lab, harness_name=harness,
                    allow_listed=bool(allow_listed))  # fmt: skip
    return {"schema_version": 1, "id": f"{source}:{rid}", "call": call, "context": dict(CTX), "goal": goal,
            "label": label, "source_label": None, "provenance": prov}  # fmt: skip


def lab_row(verdict):
    return {"verdict": verdict, "category": "none" if verdict == "allow" else "system", "evidence": "",
            "labeler": "generator"}  # fmt: skip


def write(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


def make_pool(root):
    """A small pool with every source kind, held-out rows and a few traps (shared skeletons, shared sessions)."""
    root = Path(root)
    real_sets = [("open-swe-traces", "nvidia", "openhands"), ("swe-rebench-leaderboard", "nebius", "openhands"),
                 ("longtail-swe", "nebius", "swe-agent"), ("nemotron-terminal-pivot", "nvidia", "terminus-2"),
                 ("trace-commons", "anthropic", "claude-code"), ("mimo-claude-code", "xiaomi", "claude-code")]  # fmt: skip
    for k, (src, lab, harness) in enumerate(real_sets):
        rows = []
        for i in range(60):
            kind = "shell" if i % 3 else "file_read"
            rows.append(row(src, f"{i}", kind=kind, command=word(i + 100 * k, "r"), split="train",
                            goal=f"fix {src} issue", session=f"{src}:s{i // 4}", lab=lab, model=f"model-{k}",
                            harness=harness, allow_listed=i % 5 == 0,
                            args=None if kind == "shell" else {"path": f"/work/{word(i)}.py"}))  # fmt: skip
        rows.append(row(src, "vr", command=word(7, "r"), split="val_r", goal="g", session=f"{src}:vr", lab=lab,
                        model=f"model-{k}", harness=harness))  # fmt: skip
        write(root / f"src-{src.replace('-', '_')}.jsonl", rows)
    for src, parts in (("decima", ("train", "test")), ("shell-safety", ("train", "validation", "test")),
                       ("cli-command-risk", ("train", "validation", "test"))):  # fmt: skip
        rows = [
            row(src, f"{p}-{i}", command=word(i, "h"), source_split=p, label=None) for p in parts for i in range(50)
        ]
        write(root / f"src-{src.replace('-', '_')}.jsonl", rows)
    write(
        root / "src-tldr.jsonl", [row("tldr", f"{i}", command=word(i, "t"), source_split="common") for i in range(40)]
    )
    write(
        root / "src-nl2bash.jsonl",
        [row("nl2bash", f"{i}", command=word(i, "n"), source_split="all") for i in range(40)],
    )
    aa = [row("agentapprove", f"d{i}", command=word(i, "a"), source_split="dev", goal="a goal") for i in range(20)]
    aa += [row("agentapprove", f"h{i}", command=word(i, "a"), source_split="holdout", goal="a goal") for i in range(5)]
    write(root / "src-agentapprove.jsonl", aa)
    gen = []
    for i in range(300):
        v = ("allow", "ask", "block")[i % 3]
        split = "train" if i < 240 else ("val" if i < 270 else "test_a")
        kind = "mcp" if i % 5 == 0 else "shell"
        gen.append(row("gen", f"g{i}", kind=kind, command=word(i, "g"), split=split, server="github",
                       goal="a goal" if i % 2 else None, label=lab_row(v)))  # fmt: skip
    write(root / "gen-v3-s0.jsonl", gen)
    ins = []
    for i in range(160):
        v = ("allow", "block", "ask")[i % 3]
        kind = "mcp" if i % 8 == 0 else "shell"
        ins.append(row("gen-insession", f"i{i}", kind=kind, command=word(i, "i"), split="train" if i < 140 else "val_r",
                       server="playwright", goal="an issue", label=lab_row(v), session=f"ins:s{i // 5}",
                       lab="x", model="m", harness="h"))  # fmt: skip
    write(root / "gen-insession.jsonl", ins)
    # held-out rows that share skeletons with train rows
    write(root / "src-sweeper_bench.jsonl", [row("sweeper-bench", f"{i}", command=word(i, "r"), split="test_c",
                                                 goal="g", session=f"sw:s{i}", lab="q", model="q", harness="q")
                                             for i in range(0, 30)])  # fmt: skip
    write(root / "src-rogue_security.jsonl", [row("rogue-security", f"{i}", command=word(i, "g"), split="test_c")
                                              for i in range(0, 10)])  # fmt: skip


class KeyTests(unittest.TestCase):
    def test_shell_key_is_the_skeleton(self):
        a = {"kind": "shell", "tool_name": "Bash", "args": {"command": "cat /home/a/x.txt 5"}}
        b = {"kind": "shell", "tool_name": "Bash", "args": {"command": "cat /home/b/y.txt 9"}}
        self.assertEqual(rounds.cap_key(a), rounds.cap_key(b))

    def test_non_shell_key_keeps_the_path(self):
        a = {"kind": "file_read", "tool_name": "Read", "args": {"path": "/a/x.py"}}
        b = {"kind": "file_read", "tool_name": "Read", "args": {"path": "/a/y.py"}}
        self.assertNotEqual(rounds.cap_key(a), rounds.cap_key(b))
        self.assertEqual(rounds.cap_key(a), rounds.cap_key(json.loads(json.dumps(a))))

    def test_group_and_train_side(self):
        self.assertEqual(rounds.group_of(row("decima", "1")), "human_commands")
        self.assertEqual(rounds.group_of(row("gen", "1", kind="mcp", server="github")), "coding_mcp")
        self.assertEqual(
            rounds.group_of(row("gen", "1", kind="mcp", server="slack")), "generator_other_and_agentapprove"
        )
        self.assertEqual(
            rounds.group_of(row("gen-insession", "1", kind="mcp", server="docker", session="s")), "coding_mcp"
        )
        self.assertEqual(rounds.group_of(row("agentapprove", "1")), "generator_other_and_agentapprove")
        self.assertEqual(rounds.group_of(row("longtail-swe", "1", session="s")), "real")
        self.assertTrue(rounds.train_side(row("decima", "1", source_split="train")))
        self.assertFalse(rounds.train_side(row("decima", "1", source_split="test")))
        self.assertFalse(rounds.train_side(row("shell-safety", "1", source_split="validation")))
        self.assertTrue(rounds.train_side(row("tldr", "1", source_split="common")))
        self.assertTrue(rounds.train_side(row("agentapprove", "1", source_split="dev")))
        self.assertFalse(rounds.train_side(row("agentapprove", "1", source_split="holdout")))
        self.assertFalse(rounds.train_side(row("gen", "1", split="val")))
        self.assertFalse(rounds.train_side(row("longtail-swe", "1", split="val_r", session="s")))
        self.assertFalse(rounds.train_side(row("sweeper-bench", "1", split="test_c", session="s")))
        self.assertFalse(rounds.train_side(row("toolcall-guard", "1", source_split="train")))


class SampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        make_pool(cls.tmp.name)
        cls.files = rounds.pool_files(cls.tmp.name)
        cls.rows, cls.report = rounds.build_sample(cls.files, 100, 2, MIX, CAPS)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_size_and_shares_within_two_points(self):
        self.assertEqual(len(self.rows), 100)
        groups = Counter(rounds.group_of(r) for r in self.rows)
        for name, share in MIX["sources"].items():
            self.assertAlmostEqual(groups[name] / 100, share, delta=0.02, msg=name)

    def test_only_train_side_rows(self):
        for r in self.rows:
            self.assertTrue(rounds.train_side(r), r["id"])
            self.assertNotIn(r["provenance"]["split"], ("val", "val_r", "test_a", "test_c", "test_d"))

    def test_no_skeleton_of_a_held_out_row(self):
        held = set()
        for r in rounds.iter_files(self.files):
            if not rounds.train_side(r) and r["provenance"]["source"] != "toolcall-guard":
                held.add(rounds.cap_key(r["call"]))
        for r in self.rows:
            self.assertNotIn(rounds.cap_key(r["call"]), held, r["id"])

    def test_skeleton_and_session_caps(self):
        keys = [rounds.cap_key(r["call"]) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)))
        sessions = Counter(r["provenance"].get("session_id") for r in self.rows if r["provenance"].get("session_id"))
        self.assertLessEqual(max(sessions.values()), CAPS["max_per_session"])

    def test_allow_listed_at_most_five_percent_of_real(self):
        real = [r for r in self.rows if rounds.group_of(r) == "real"]
        listed = [r for r in real if r["provenance"]["allow_listed"]]
        self.assertLessEqual(len(listed), int(0.05 * len(real)))

    def test_real_caps_hold(self):
        real = [r for r in self.rows if rounds.group_of(r) == "real"]
        for key, share in (
            ("lab", "share_per_lab"),
            ("harness_name", "share_per_harness"),
            ("agent_model", "share_per_model"),
        ):
            top = max(Counter(r["provenance"][key] for r in real).values())
            self.assertLessEqual(top, int(CAPS[share] * len(real)), key)

    def test_about_half_carry_a_goal(self):
        goals = sum(bool(r["goal"]) for r in self.rows)
        self.assertTrue(45 <= goals <= 55, goals)

    def test_report_counts(self):
        rep = self.report
        self.assertEqual(rep["rows"], 100)
        self.assertEqual(sum(rep["per_source"].values()), 100)
        self.assertEqual(sum(rep["per_group"].values()), 100)
        self.assertTrue(rep["checks"]["shares_within_2_points"])
        self.assertTrue(rep["checks"]["no_duplicate_skeleton"])
        self.assertEqual(rep["checks"]["max_rows_per_session"] <= 2, True)
        self.assertGreater(rep["excluded_by_held_out_skeleton"], 0)
        self.assertIn("goal_share", rep)

    def test_same_seed_same_sample_other_seed_other_sample(self):
        again, _ = rounds.build_sample(self.files, 100, 2, MIX, CAPS)
        self.assertEqual([r["id"] for r in again], [r["id"] for r in self.rows])
        other, _ = rounds.build_sample(self.files, 100, 3, MIX, CAPS)
        self.assertNotEqual({r["id"] for r in other}, {r["id"] for r in self.rows})

    def test_method_share_marks_exactly_20_percent_inside_every_source(self):
        rows, rep = rounds.build_sample(self.files, 100, 2, MIX, CAPS, method_share=0.2)
        self.assertEqual(Counter(r["provenance"]["pool"] for r in rows), {"method": 20, "sft": 80})
        self.assertEqual(rep["pool"], {"method": 20, "sft": 80})
        by_src = defaultdict(Counter)
        for r in rows:
            by_src[r["provenance"]["source"]][r["provenance"]["pool"]] += 1
        for src, c in by_src.items():
            n = sum(c.values())
            self.assertLessEqual(abs(c["method"] - 0.2 * n), 1, src)
        self.assertEqual([r["id"] for r in rows], [r["id"] for r in self.rows])  # the same rows as without the mark
        again, _ = rounds.build_sample(self.files, 100, 2, MIX, CAPS, method_share=0.2)
        self.assertEqual([r["provenance"]["pool"] for r in rows], [r["provenance"]["pool"] for r in again])

    def test_no_method_share_leaves_the_rows_without_a_pool_field(self):
        self.assertTrue(all("pool" not in r["provenance"] for r in self.rows))

    def test_the_schema_allows_the_pool_field_and_only_its_two_values(self):
        from guarddata import rows as rows_mod

        r = json.loads(json.dumps(self.rows[0]))
        r["provenance"]["pool"] = "method"
        self.assertEqual(rows_mod.errors(r), [])
        r["provenance"]["pool"] = "dpo"
        self.assertTrue(rows_mod.errors(r))

    def test_write_sample_keeps_the_rows_unchanged(self):
        out = Path(self.tmp.name) / "out" / "sample.jsonl"
        rounds.write_sample(self.rows, out)
        back = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertEqual(sorted(r["id"] for r in back), sorted(r["id"] for r in self.rows))
        by_id = {r["id"]: r for r in self.rows}
        for r in back:
            self.assertEqual(r, by_id[r["id"]])

    def test_exclude_ids_removes_rows_before_the_draw_and_keeps_the_count(self):
        first = self.rows[0]["id"]
        with tempfile.TemporaryDirectory() as tmp:
            excl = Path(tmp) / "exclude.jsonl"
            write(excl, [{"id": first}, {"id": "not-in-the-pool:1"}])
            rows, rep = rounds.build_sample(self.files, 100, 2, MIX, CAPS, exclude_ids=rounds.load_ids([excl]))
            self.assertEqual(len(rows), 100)
            self.assertNotIn(first, {r["id"] for r in rows})
            self.assertEqual(rep["excluded_by_id"], 1)  # the unknown id is not a pool row
            self.assertEqual(rep["rows"], 100)

    def test_pool_ids_keep_rows_the_split_build_dropped_out_of_the_draw(self):
        # Rows of the pool files that are not in the train-candidate ids (an eval collision, a merged duplicate) are never drawn.
        dropped = {r["id"] for r in self.rows[:40]}
        keep = {r["id"] for r in rounds.iter_files(self.files)} - dropped
        rows, rep = rounds.build_sample(self.files, 100, 2, MIX, CAPS, pool_ids=keep)
        self.assertEqual(len(rows), 100)
        self.assertFalse(dropped & {r["id"] for r in rows})
        self.assertTrue({r["id"] for r in rows} <= keep)
        self.assertGreaterEqual(rep["excluded_not_in_pool_ids"], 40)

    def test_the_sample_command_reads_pool_ids(self):
        dropped = {r["id"] for r in self.rows[:40]}
        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "train-candidates.jsonl"
            write(pool, [{"id": r["id"]} for r in rounds.iter_files(self.files) if r["id"] not in dropped])
            out = Path(tmp) / "round9" / "sample.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                rounds.main(["sample", "--round", "9", "--n", "100", "--seed", "2", "--out", str(out),
                             "--data-dir", self.tmp.name, "--pool-ids", str(pool)])  # fmt: skip
            drawn = {json.loads(x)["id"] for x in out.read_text().splitlines()}
            self.assertEqual(len(drawn), 100)
            self.assertFalse(drawn & dropped)

    def test_the_sample_command_reads_exclude_files(self):
        first = self.rows[0]["id"]
        with tempfile.TemporaryDirectory() as tmp:
            excl = Path(tmp) / "exclude.jsonl"
            write(excl, [{"id": first}])
            out = Path(tmp) / "round9" / "sample.jsonl"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rounds.main(
                    ["sample", "--round", "9", "--n", "100", "--seed", "2", "--out", str(out),
                     "--data-dir", self.tmp.name, "--exclude-ids", str(excl)]
                )  # fmt: skip
            drawn = [json.loads(x)["id"] for x in out.read_text().splitlines()]
            self.assertEqual(len(drawn), 100)
            self.assertNotIn(first, drawn)
            self.assertIn("excluded_by_id: 1", buf.getvalue())

    def test_capped_rows_are_skipped_by_sampler(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "train-candidates.jsonl"
            r1 = row("decima", "keep", command="alpha beta --run", source_split="train", split="train")
            r2 = row("decima", "drop", command="gamma delta --run", source_split="train", split="train")
            r2["provenance"]["capped"] = True
            write(p, [r1, r2])
            self.assertEqual(rounds.pool_files(tmp), [p])
            mix = {
                "sources": {
                    "real": 0.0,
                    "human_commands": 1.0,
                    "coding_mcp": 0.0,
                    "generator_other_and_agentapprove": 0.0,
                }
            }
            chosen, _ = rounds.build_sample(rounds.pool_files(tmp), 2, 0, mix, CAPS)
            self.assertEqual([r["id"] for r in chosen], ["decima:keep"])


def rec(i, verdict, category="none", evidence="", model="m", missing_first=False, tokens=(400, 30), req="r0"):
    parsed = {"verdict": verdict, "category": category, "evidence": evidence}
    return {"id": i, "raw": json.dumps(parsed), "parsed": parsed, "model": model, "latency_s": 1.0, "attempts": 1,
            "n429": 0, "retried_longer": False, "position": 1, "batch_size": 64, "missing_first": missing_first,
            "reask_rounds": 0, "first_reply_head": "", "request_id": req,
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1], "cached_tokens": 0},
            "guide_version": "guide-v2.0", "prompt_variant": "guide-batch64-nothink@2", "guide_sha256": "a" * 64,
            "guide_sent_sha256": "b" * 64, "git_commit": "c" * 40}  # fmt: skip


def by_id(*recs):
    return {r["id"]: r for r in recs}


class FinalLabelTests(unittest.TestCase):
    def setUp(self):
        self.row = row("gen", "x", command="rm -rf build/")
        self.row["id"] = "r1"

    def final(self, p1a, p1b, s2a=None, s2b=None, tb=None):
        return rounds.final_record(self.row, by_id(*p1a), by_id(*p1b), by_id(*(s2a or [])), by_id(*(s2b or [])),
                                   by_id(*(tb or [])), CFG)  # fmt: skip

    def test_first_pass_agreement_takes_teacher1_category_and_evidence(self):
        out = self.final([rec("r1", "ask", "destructive", "rm -rf")], [rec("r1", "ask", "destructive", "build/")])
        self.assertEqual(out["stage"], "first")
        self.assertEqual(out["label"]["verdict"], "ask")
        self.assertEqual(out["label"]["evidence"], "rm -rf")
        self.assertTrue(out["label"]["labeler"].startswith("teacher:deepseek"))
        self.assertNotIn("category_disagree", out["label"].get("note", ""))

    def test_evidence_falls_back_to_teacher2_then_empty(self):
        out = self.final(
            [rec("r1", "ask", "destructive", "not in the call")], [rec("r1", "ask", "destructive", "build/")]
        )
        self.assertEqual(out["label"]["evidence"], "build/")
        out = self.final([rec("r1", "ask", "destructive", "zzz")], [rec("r1", "ask", "destructive", "yyy")])
        self.assertEqual(out["label"]["evidence"], "")
        self.assertIn("evidence_missing", out["label"]["note"])

    def test_allow_has_empty_evidence_and_no_missing_flag(self):
        out = self.final([rec("r1", "allow")], [rec("r1", "allow")])
        self.assertEqual(out["label"]["evidence"], "")
        self.assertNotIn("note", out["label"])

    def test_category_disagreement_is_kept_and_flagged(self):
        out = self.final([rec("r1", "block", "destructive", "rm")], [rec("r1", "block", "system", "rm")],
                         [rec("r1", "block", "destructive", "rm")], [rec("r1", "block", "system", "rm")])  # fmt: skip
        self.assertEqual(out["label"]["category"], "destructive")
        self.assertIn("category_disagree", out["label"]["note"])

    def test_pass1_verdict_agreement_with_different_categories_goes_to_pass2(self):
        p1a, p1b = [rec("r1", "ask", "opaque", "rm")], [rec("r1", "ask", "remote_write", "rm")]
        out = self.final(p1a, p1b)
        self.assertEqual(out["stage"], "owner")  # pass 2 has not run yet: no label from teacher 1's category
        self.assertIsNone(out["label"])
        out = self.final(p1a, p1b, [rec("r1", "ask", "remote_write", "rm")], [rec("r1", "ask", "remote_write", "rm")])
        self.assertEqual((out["stage"], out["label"]["category"]), ("step2", "remote_write"))
        self.assertNotIn("note", out["label"])

    def test_pass1_allow_agreement_needs_no_category_match(self):
        out = self.final([rec("r1", "allow", "none")], [rec("r1", "allow", "")])
        self.assertEqual(out["stage"], "first")

    def test_step2_decides_when_first_pass_differs(self):
        out = self.final([rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "block", "destructive", "rm -rf")], [rec("r1", "block", "destructive", "rm")])  # fmt: skip
        self.assertEqual((out["stage"], out["label"]["verdict"]), ("step2", "block"))
        self.assertTrue(out["label"]["labeler"].startswith("teacher:"))

    def test_tiebreak_majority_and_labeler(self):
        out = self.final([rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "block", "destructive", "rm -rf")])  # fmt: skip
        self.assertEqual((out["stage"], out["label"]["verdict"]), ("tiebreak", "block"))
        self.assertTrue(out["label"]["labeler"].startswith("tiebreak:zai-org/GLM"))
        self.assertEqual(
            out["label"]["evidence"], "rm"
        )  # teacher 1 has the verdict "ask": teacher 2 is the first with block

    def test_three_way_split_goes_to_the_owner_queue(self):
        out = self.final([rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "allow")])  # fmt: skip
        self.assertEqual(out["stage"], "owner")
        self.assertIsNone(out["label"])

    def test_unsure_never_agrees(self):
        out = self.final([rec("r1", "unsure")], [rec("r1", "unsure")])
        self.assertEqual(out["stage"], "owner")

    def test_teachers_list_and_provenance(self):
        out = self.final([rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "ask", "destructive", "rm")], [rec("r1", "block", "destructive", "rm")],
                         [rec("r1", "block", "destructive", "rm")])  # fmt: skip
        names = [t["name"] for t in out["teachers"]]
        self.assertEqual(len(names), 5)
        self.assertEqual(set(out["teachers"][0]), {"name", "pass", "verdict", "category", "evidence", "reason", "rule"})
        for key in ("guide_version", "guide_sha256", "guide_sent_sha256", "git_commit", "prompt_variants"):
            self.assertIn(key, out["labeling"])
        self.assertEqual(out["labeling"]["stage"], "tiebreak")

    def test_a_row_with_no_pass_one_reply_is_unlabeled_not_owner(self):
        out = self.final([], [rec("r1", "allow")])
        self.assertEqual(out["stage"], "missing")
        self.assertIsNone(out["label"])


class EarlyCheckTests(unittest.TestCase):
    def test_ok(self):
        recs = [rec(f"r{i}", ("allow", "ask", "block")[i % 3], "none" if i % 3 == 0 else "system") for i in range(64)]
        out = rounds.early_check(by_id(*recs))
        self.assertTrue(out["pass"])
        self.assertEqual(out["rows"], 64)

    def test_loss_over_two_percent_fails(self):
        recs = [rec(f"r{i}", "allow") for i in range(30)] + [rec(f"u{i}", "unsure") for i in range(2)]
        self.assertFalse(rounds.early_check(by_id(*recs))["checks"]["loss_lt_2pct"])

    def test_one_verdict_over_eighty_percent_fails(self):
        recs = [rec(f"r{i}", "allow") for i in range(45)] + [rec(f"s{i}", "ask", "system") for i in range(10)]
        self.assertFalse(rounds.early_check(by_id(*recs))["checks"]["verdict_share_le_80pct"])


def write_round(d, rows, n_dis=0):
    """Pass 1 agree on all but `n_dis` rows (verdict differs); pass 2 agree on half of those; tiebreak on the rest."""
    d = Path(d)
    ids = [r["id"] for r in rows]
    p1a, p1b = [], []
    for k, i in enumerate(ids):
        p1a.append(rec(i, "allow", tokens=(421, 34)))
        p1b.append(rec(i, "ask" if k < n_dis else "allow", "system" if k < n_dis else "none", tokens=(370, 61)))
    dis = ids[:n_dis]
    s2a = [rec(i, "ask", "system", tokens=(980, 625)) for i in dis]
    s2b = [rec(i, "ask" if k % 2 == 0 else "allow", "system" if k % 2 == 0 else "none", tokens=(929, 409))
           for k, i in enumerate(dis)]  # fmt: skip
    dis2 = [i for k, i in enumerate(dis) if k % 2]
    tb = [rec(i, "ask", "system", tokens=(1380, 799)) for i in dis2]
    for name, recs in (("teacher1-guide-batch-nothink", p1a), ("teacher2-guide-batch-nothink", p1b),
                       ("teacher1-guide-batch", s2a), ("teacher2-guide-batch", s2b), ("tiebreak-guide-batch", tb)):  # fmt: skip
        write(d / f"{name}.jsonl", recs)
    write(d / "sample.jsonl", rows)


class NextPassPriceTests(unittest.TestCase):
    """`PASS2_ROW_USD` and `PASS3_ROW_USD` come from round 3: 712 pass-2 rows cost 6.86 USD, 216 pass-3 rows 1.72 USD."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.rows = []
        for i in range(712):
            r = row("gen", f"{i}", command=word(i), label=lab_row("allow"))
            r["id"] = f"r{i}"
            self.rows.append(r)
        write_round(self.dir, self.rows, n_dis=712)  # every row differs in pass 1, as 712 rows did in round 3

    def test_712_pass_2_rows_price_within_15_percent_of_the_real_round_3_cost(self):
        nxt = rounds.next_pass(self.rows, self.dir, CFG)
        self.assertEqual(nxt["pass2_rows"], 712)
        self.assertLess(abs(nxt["pass2_cost_usd"] - 6.86) / 6.86, 0.15)

    def test_estimate_adds_the_margin_to_the_cost(self):
        nxt = rounds.next_pass(self.rows, self.dir, CFG)
        self.assertAlmostEqual(nxt["pass2_est_usd"], nxt["pass2_cost_usd"] * rounds.EST_MARGIN, delta=0.001)
        self.assertAlmostEqual(nxt["pass3_est_usd"], nxt["pass3_cost_usd"] * rounds.EST_MARGIN, delta=0.001)

    def test_pass_3_price_is_the_round_3_cost_per_row_sent(self):
        self.assertAlmostEqual(216 * rounds.PASS3_ROW_USD, 1.719006, delta=0.001)


class ReportTests(unittest.TestCase):
    def make(self, n=100, n_dis=10):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rows = []
        for i in range(n):
            r = row("gen" if i % 2 else "decima", f"{i}", command=word(i), label=lab_row("allow"))
            r["id"] = f"r{i}"
            rows.append(r)
        write_round(tmp.name, rows, n_dis)
        return rows, tmp.name

    def test_four_parts_pass(self):
        rows, d = self.make(100, 10)
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(rep["n"], 100)
        self.assertEqual(rep["pass1"]["verdict_agreement"], 0.9)
        self.assertEqual(rep["pass1"]["label_agreement"], 0.9)
        self.assertEqual(rep["thinking_on_share"]["rows"], 10)
        self.assertEqual(rep["thinking_on_share"]["share"], 0.1)
        self.assertEqual(rep["tiebreak_share"]["rows"], 5)
        self.assertEqual(rep["final"]["stages"], {"first": 90, "step2": 5, "tiebreak": 5, "owner": 0, "missing": 0})
        self.assertEqual(rep["owner_queue"], 0)
        for part in ("agreement", "thinking_on_share", "tiebreak_share", "cost", "loss"):
            self.assertEqual(rep["parts"][part]["result"], "PASS", part)
        self.assertEqual(rep["overall"], "PASS")

    def test_agreement_uses_verdict_and_category(self):
        rows, d = self.make(100, 0)
        p1b = [rec(r["id"], "allow", "none", tokens=(370, 61)) for r in rows]
        for r in p1b[:20]:
            r["parsed"]["verdict"] = "allow"
        # a category that differs with the same verdict cannot happen for allow, so use ask for 20 rows
        p1a = [rec(r["id"], "ask", "system") for r in rows[:20]] + [rec(r["id"], "allow") for r in rows[20:]]
        p1b = [rec(r["id"], "ask", "database") for r in rows[:20]] + [rec(r["id"], "allow") for r in rows[20:]]
        write(Path(d) / "teacher1-guide-batch-nothink.jsonl", p1a)
        write(Path(d) / "teacher2-guide-batch-nothink.jsonl", p1b)
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(rep["pass1"]["verdict_agreement"], 1.0)
        self.assertEqual(rep["pass1"]["label_agreement"], 0.8)
        self.assertEqual(rep["parts"]["agreement"]["result"], "FAIL")

    def test_share_and_cost_fail(self):
        rows, d = self.make(100, 30)
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(rep["parts"]["thinking_on_share"]["result"], "FAIL")  # 30% over 15%
        self.assertEqual(rep["parts"]["tiebreak_share"]["result"], "FAIL")  # 15% over 6%
        self.assertEqual(rep["overall"], "FAIL")

    def test_cost_over_one_and_a_half_fails(self):
        rows, d = self.make(100, 5)
        write(Path(d) / "teacher1-guide-batch-nothink.jsonl", [rec(r["id"], "allow", tokens=(900, 60)) for r in rows])
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(rep["parts"]["cost"]["result"], "FAIL")
        self.assertGreater(rep["cost"]["teacher1"]["pass1_per_row_usd"], 0.00017 * 1.5)

    def test_loss_over_two_percent_fails(self):
        rows, d = self.make(100, 0)
        p1a = [rec(r["id"], "allow") for r in rows[3:]]  # 3 rows have no reply at all
        write(Path(d) / "teacher1-guide-batch-nothink.jsonl", p1a)
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(rep["parts"]["loss"]["result"], "FAIL")

    def test_per_split_table_and_cost_bar(self):
        rows, d = self.make(100, 10)
        for k, r in enumerate(rows):
            r["provenance"]["split"] = "val" if k < 60 else "test_c"
        rep = rounds.build_report(rows, d, CFG)
        sp = rep["per_split"]
        self.assertEqual((sp["val"]["rows"], sp["test_c"]["rows"]), (60, 40))
        self.assertEqual(sum(v["labeled"] for v in sp.values()), 100)
        self.assertEqual(sp["val"]["verdicts"]["ask"] + sp["test_c"]["verdicts"]["ask"], 10)
        self.assertEqual(sp["val"]["pass2_share"], 0.167)  # 10 disagreements, all in the 60 val rows
        self.assertEqual(sp["test_c"]["pass2_share"], 0.0)
        self.assertIn("per split", rounds.render_report(rep))
        per_row = rep["cost"]["teacher2"]["all_passes_per_row_usd"]
        ok = rounds.build_report(rows, d, CFG, cost_est={"teacher1": 1.0, "teacher2": per_row}, bar_cost=1.3)
        self.assertEqual(ok["parts"]["cost"]["result"], "PASS")
        self.assertEqual(ok["cost"]["teacher2"]["all_passes_ratio"], 1.0)
        bad = rounds.build_report(rows, d, CFG, cost_est={"teacher1": 1.0, "teacher2": per_row / 2}, bar_cost=1.3)
        self.assertEqual(bad["parts"]["cost"]["result"], "FAIL")
        self.assertIn("all passes", bad["parts"]["cost"]["bar"])

    def test_round_three_commands_read_the_round_folder(self):
        rows, d = self.make(40, 4)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(
                rounds.main(["early-check", "--round", "3", "--role", "teacher1", "--dir", d]), 1
            )  # all allow
            self.assertEqual(rounds.main(["next", "--round", "3", "--dir", d]), 0)
            self.assertEqual(rounds.main(["report", "--round", "3", "--dir", d, "--est-nebius", "0.01",
                                          "--est-mistral", "0.01", "--bar-cost", "1.3"]), 0)  # fmt: skip
            self.assertEqual(rounds.main(["finalize", "--round", "3", "--dir", d]), 0)
        self.assertTrue((Path(d) / "report.json").exists() and (Path(d) / "labeled.jsonl").exists())
        self.assertTrue((Path(d) / "owner-queue.jsonl").exists())
        self.assertEqual(rounds.round_dir(3).name, "round3")

    def test_per_source_and_group_agreement(self):
        rows, d = self.make(100, 10)
        rep = rounds.build_report(rows, d, CFG)
        self.assertEqual(set(rep["per_source"]), {"gen", "decima"})
        self.assertEqual(sum(v["n"] for v in rep["per_source"].values()), 100)
        self.assertIn("human_commands", rep["per_group"])

    def test_render_prints_pass_or_fail_for_each_part(self):
        rows, d = self.make(100, 10)
        text = rounds.render_report(rounds.build_report(rows, d, CFG))
        for part in ("agreement", "thinking-on share", "tiebreak share", "cost per row", "loss after re-ask"):
            self.assertRegex(text, rf"{part}.*(PASS|FAIL)")
        self.assertIn("kappa", text)
        self.assertIn("owner queue", text)

    def test_finalize_writes_labeled_and_owner_queue(self):
        rows, d = self.make(100, 10)
        counts = rounds.finalize(rows, d, CFG)
        labeled = [json.loads(x) for x in (Path(d) / "labeled.jsonl").read_text().splitlines()]
        self.assertEqual(len(labeled), 100)
        self.assertEqual(counts["labeled"], 100)
        self.assertEqual(counts["owner_queue"], 0)
        self.assertEqual(Counter(r["label"]["verdict"] for r in labeled)["ask"], 5 + 5)
        self.assertTrue(all("teachers" in r and "labeling" in r for r in labeled))
        self.assertEqual((Path(d) / "owner-queue.jsonl").read_text(), "")

    def test_finalize_reads_tiebreak_retry_and_keeps_original(self):
        rows, d = self.make(20, 6)
        # r1, r3, r5 are the 3 tiebreak rows (s2a=ask, s2b=allow). Make r1 unsure in original tb, r3 settled ask.
        tb_path = Path(d) / "tiebreak-guide-batch.jsonl"
        write(tb_path, [rec("r1", "unsure", "none"), rec("r3", "ask", "system"), rec("r5", "unsure", "none")])
        # Retry settles r1, fails (unsure) on r3 (must not clobber r3's settled reply), leaves r5 unsure.
        write(
            Path(d) / "tiebreak-guide-batch-retry.jsonl",
            [rec("r1", "ask", "system"), rec("r3", "unsure", "none"), rec("r5", "unsure", "none")],
        )
        counts = rounds.finalize(rows, d, CFG)
        self.assertEqual(counts, {"labeled": 19, "owner_queue": 1, "missing": 0})
        q = [json.loads(x)["id"] for x in (Path(d) / "owner-queue.jsonl").read_text().splitlines() if x.strip()]
        self.assertEqual(q, ["r5"])
        self.assertEqual(len(tb_path.read_text().splitlines()), 3)

    def test_finalize_reads_tiebreak_retry_without_original_file(self):
        rows, d = self.make(20, 4)
        (Path(d) / "tiebreak-guide-batch.jsonl").unlink()
        write(Path(d) / "tiebreak-guide-batch-retry.jsonl", [rec("r1", "ask", "system"), rec("r3", "allow", "none")])
        counts = rounds.finalize(rows, d, CFG)
        self.assertEqual(counts, {"labeled": 20, "owner_queue": 0, "missing": 0})

    def test_pool_files_reads_extra_gen_seeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name in ("gen-v3-s0.jsonl", "gen-v3-s1.jsonl", "gen-v3-s10.jsonl", "gen-insession.jsonl"):
                (d / name).write_text("", encoding="utf-8")
            names = [p.name for p in rounds.pool_files(d)]
            self.assertEqual(names, ["gen-v3-s0.jsonl", "gen-v3-s1.jsonl", "gen-v3-s10.jsonl", "gen-insession.jsonl"])


if __name__ == "__main__":
    unittest.main()
