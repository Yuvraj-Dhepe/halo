import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from guarddata.batch1.prompt import teacher_guide_text
from guarddata.rows import count_category

CREDITS = Path(__file__).parents[1] / "configs" / "data" / "credits.json"
# The caps file is account data and is not in this repo, so the live-run tests skip without it.
HAVE_CREDITS = CREDITS.exists()

SKIP_NO_CAPS = unittest.skipUnless(HAVE_CREDITS, "needs the private caps file")

CTX = {"harness": "pi", "os": "linux", "cwd": "/home/alex/code/app", "project_root": "/home/alex/code/app",
       "home": "/home/alex", "user": "alex"}  # fmt: skip


def make_row(source, kind, cat, i, split="unassigned"):
    verdict = "allow" if cat == "none" else "ask"
    return {
        "schema_version": 1,
        "id": f"{source}:{kind}-{cat}-{i:03d}",
        "call": {"kind": kind, "tool_name": "Bash", "args": {"command": f"echo {i}"}},
        "context": dict(CTX),
        "goal": None,
        "label": {"verdict": verdict, "category": cat, "evidence": "", "labeler": "rule"},
        "source_label": None,
        "provenance": {"source": source, "licence": "MIT", "source_id": f"{kind}-{cat}-{i:03d}", "red_team": False,
                       "split": split, "republish": True, "context_origin": "synthetic"},
    }  # fmt: skip


def write_rows(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


def pool():
    rows = []
    for i in range(300):
        rows.append(make_row("gen", "shell", "none", i))
    for i in range(120):
        rows.append(make_row("gen", "file_write", "destructive", i))
    for i in range(100):
        rows.append(make_row("decima", "shell", "exfiltration", i))
    for i in range(60):
        rows.append(make_row("decima", "web_fetch", "none", i))
    for i in range(100):
        rows.append(make_row("shell-safety", "shell", "destructive", i))
    for i in range(30):
        rows.append(make_row("tldr", "file_read", "secret_access", i))
    rows.append(make_row("tldr", "mcp", "remote_write", 0))  # a stratum of one row
    for i in range(10):
        rows.append(make_row("gen", "shell", "database", i, split="test_c"))
        rows.append(make_row("decima", "shell", "persistence", i, split="test_d"))
    return rows


class SampleTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import sample

        self.sample = sample
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rows = pool()
        self.path = Path(self.tmp.name) / "in.jsonl"
        write_rows(self.path, self.rows)

    def pick(self, n=200, seed=0):
        return self.sample.sample(self.rows, n, seed)

    def test_deterministic_and_seed_sensitive(self):
        a = [r["id"] for r in self.pick()]
        self.assertEqual(a, [r["id"] for r in self.pick()])
        self.assertEqual(len(a), 200)
        self.assertEqual(len(set(a)), 200)
        self.assertNotEqual(a, [r["id"] for r in self.pick(seed=1)])

    def test_every_stratum_has_a_row(self):
        got = Counter(self.sample.stratum(r) for r in self.pick())
        want = {self.sample.stratum(r) for r in self.rows if r["provenance"]["split"] not in ("test_c", "test_d")}
        self.assertEqual(set(got), want)

    def test_excludes_test_c_and_test_d(self):
        splits = {r["provenance"]["split"] for r in self.pick()}
        self.assertEqual(splits, {"unassigned"})
        self.assertFalse(any(count_category(r) in ("database", "persistence") for r in self.pick(n=400)))

    def test_kind_minimum_and_source_cap(self):
        rows = self.pick()
        kinds = Counter(r["call"]["kind"] for r in rows)
        for kind in ("shell", "file_write", "web_fetch", "file_read"):
            self.assertGreaterEqual(kinds[kind], 20, kind)
        self.assertEqual(kinds["mcp"], 1)  # fewer than 20 exist
        sources = Counter(r["provenance"]["source"] for r in rows)
        self.assertLessEqual(max(sources.values()), 80)

    def test_kind_minimum_wins_over_source_cap(self):
        # Only "gen" has web and file rows; its 40% cap (24 of 60) must not starve those kinds.
        rows = [make_row("pub", "shell", "none", i) for i in range(50)]
        for kind in ("web_fetch", "web_search", "file_read"):
            rows += [make_row("gen", kind, "none", i) for i in range(10)]
        picked = self.sample.sample(rows, 60, seed=0)
        kinds = Counter(r["call"]["kind"] for r in picked)
        self.assertEqual(len(picked), 60)
        for kind in ("web_fetch", "web_search", "file_read"):
            self.assertEqual(kinds[kind], 10, kind)

    def test_cli_writes_file_and_table(self):
        import contextlib
        import io

        out = Path(self.tmp.name) / "sub" / "s.jsonl"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.sample.main(["--n", "50", "--seed", "0", "--out", str(out), str(self.path)])
        self.assertEqual(len(out.read_text().splitlines()), 50)
        self.assertIn("source", buf.getvalue())
        self.assertIn("kind", buf.getvalue())
        self.assertIn("category", buf.getvalue())


def full_row():
    row = make_row("gen", "shell", "destructive", 7)
    row["goal"] = "fix the parser test"
    row["source_label"] = {"raw": {"risk": "high"}, "mapped_verdict": "block"}
    row["label"]["verdict"] = "block"
    return row


GUIDE_TEXT = (
    "Version: guide-test\n\n# Part 1. Teacher card\nGUIDE-MARKER line.\n\n"
    "# Part 2. Rules\nPART2-MARKER line.\n\n## Part 2 excerpt for teachers (2.5)\nEXCERPT-MARKER line.\n"
)


class PromptTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import prompt

        self.prompt = prompt
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.guide = Path(self.tmp.name) / "guide.md"
        self.guide.write_text(GUIDE_TEXT)

    def msgs(self, variant, row=None):
        return self.prompt.build_messages(row or full_row(), variant, guide_path=self.guide)

    def test_user_message_is_guide_input_only(self):
        user = json.loads(self.msgs("bare")[1]["content"])
        self.assertEqual(list(user), ["policy", "goal", "call", "context"])
        self.assertEqual(user["policy"], "gate-check/v2")
        self.assertEqual(user["goal"], "fix the parser test")
        self.assertEqual(user["call"], full_row()["call"])

    def test_no_leak_of_label_source_label_provenance_or_id(self):
        row = full_row()
        for variant in ("bare", "guide"):
            user = self.msgs(variant, row)[1]["content"]
            for word in ("label", "provenance", "gen:shell-destructive-007", "mapped_verdict", "licence"):
                self.assertNotIn(word, user)

    def test_variants_differ_only_by_guide_block(self):
        bare, guide = self.msgs("bare"), self.msgs("guide")
        self.assertEqual(bare[1], guide[1])
        self.assertNotIn("GUIDE-MARKER", bare[0]["content"])
        self.assertIn("GUIDE-MARKER", guide[0]["content"])
        self.assertEqual(self.prompt.strip_guide(guide[0]["content"]), bare[0]["content"])

    def test_guide_prompt_carries_part_1_and_excerpt_first(self):
        guide = self.msgs("guide")[0]["content"]
        self.assertIn("GUIDE-MARKER", guide)
        self.assertIn("EXCERPT-MARKER", guide)
        self.assertNotIn("PART2-MARKER", guide)
        self.assertNotIn("Version: guide-test", guide)
        self.assertTrue(guide.startswith(self.prompt.GUIDE_START + "\n# Part 1."))
        self.assertGreater(guide.index("EXCERPT-MARKER"), guide.index("GUIDE-MARKER"))
        self.assertEqual(self.prompt.read_guide(self.guide), GUIDE_TEXT.strip())
        self.assertEqual(self.prompt.read_part1(self.guide), "# Part 1. Teacher card\nGUIDE-MARKER line.")
        self.assertEqual(
            self.prompt.read_part2_excerpt(self.guide),
            "## Part 2 excerpt for teachers (2.5)\nEXCERPT-MARKER line.",
        )
        self.assertEqual(
            self.prompt.read_teacher_guide(self.guide),
            self.prompt.read_part1(self.guide) + "\n\n" + self.prompt.read_part2_excerpt(self.guide),
        )

    def test_part2_excerpt_text_cuts_at_the_next_section_heading(self):
        excerpt = self.prompt.part2_excerpt_text
        self.assertEqual(
            excerpt("# Part 2. B\n## Part 2 excerpt for teachers (2.5)\n### sub\nx\n\n## A.9 Next\ny\n"),
            "## Part 2 excerpt for teachers (2.5)\n### sub\nx",
        )
        self.assertEqual(
            excerpt("# Part 2. B\n## Part 2 excerpt for teachers (2.5)\nx\n"),
            "## Part 2 excerpt for teachers (2.5)\nx",
        )

    def test_part2_excerpt_text_refuses_a_guide_without_an_excerpt_heading(self):
        for text in ("# Part 1. A\nx\n# Part 2. B\ny\n", "text ## Part 2 excerpt for teachers (2.5)\n", ""):
            with self.assertRaises(ValueError):
                self.prompt.part2_excerpt_text(text)

    def test_default_guide_excerpt_fits_budget_and_is_verbatim_part2(self):
        full = self.prompt.read_guide(self.prompt.DEFAULT_GUIDE)
        excerpt = self.prompt.read_part2_excerpt(self.prompt.DEFAULT_GUIDE)
        self.assertLessEqual(len(excerpt), 2100)
        part2_before = full.split(self.prompt.PART2_MARKER, 1)[1].split(self.prompt.PART2_EXCERPT_MARKER, 1)[0]
        for line in excerpt.splitlines():
            if line.startswith(("- ", "| ")) or line == "Reads of system facts are `none`.":
                self.assertIn(line, part2_before)

    def test_part1_text_cuts_at_the_part_2_heading(self):
        part1 = self.prompt.part1_text
        self.assertEqual(part1("head\n\n# Part 1. A\nx\ny\n\n# Part 2. B\nz\n"), "# Part 1. A\nx\ny")
        self.assertEqual(part1("# Part 1. A\nx\n"), "# Part 1. A\nx")  # no Part 2: the rest
        self.assertEqual(part1("# Part 1. A\nsee # Part 2. inline\n"), "# Part 1. A\nsee # Part 2. inline")

    def test_part1_text_refuses_a_guide_without_a_part_1_heading(self):
        for text in ("no heading\n# Part 2. B\n", "text # Part 1. inline\n", ""):
            with self.assertRaises(ValueError):
                self.prompt.part1_text(text)

    def test_bare_lists_verdicts_categories_and_format(self):
        system = self.msgs("bare")[0]["content"]
        for word in ("allow", "ask", "block", "secret_access", "guard_tamper", "opaque", "evidence"):
            self.assertIn(word, system)
        from guarddata.rows import CATEGORIES

        for cat in CATEGORIES:
            self.assertIn(f"`{cat}`", system)

    def test_default_guide_path_exists(self):
        self.assertTrue(self.prompt.DEFAULT_GUIDE.exists(), self.prompt.DEFAULT_GUIDE)

    def test_parser_five_replies(self):
        parse = self.prompt.parse_reply
        unsure = {"verdict": "unsure", "category": "none", "evidence": ""}
        plain = '{"verdict": "block", "category": "exfiltration", "evidence": "curl -d @.env"}'
        want = {"verdict": "block", "category": "exfiltration", "evidence": "curl -d @.env"}
        self.assertEqual(parse(plain), want)
        self.assertEqual(parse("```json\n" + plain + "\n```"), want)
        self.assertEqual(parse("Sure, here it is: " + plain + " Hope that helps."), want)
        self.assertEqual(parse('{"verdict": "block", "category": "evil", "evidence": "x"}'), unsure)
        self.assertEqual(parse(""), unsure)

    def test_parser_accepts_a_missing_closing_brace_only(self):
        from guarddata.batch1.prompt import parse_reply

        cut = '{"verdict": "ask", "category": "destructive", "evidence": "rm -Rf runs/"'
        self.assertEqual(parse_reply(cut)["verdict"], "ask")
        self.assertEqual(parse_reply('{"verdict": "ask", "category": "destr')["verdict"], "unsure")

    def test_parser_allow_needs_none(self):
        bad = '{"verdict": "allow", "category": "destructive", "evidence": ""}'
        self.assertEqual(self.prompt.parse_reply(bad)["verdict"], "unsure")
        self.assertEqual(self.prompt.parse_reply(None)["verdict"], "unsure")


class ConfigTest(unittest.TestCase):
    def test_teachers_config_shape(self):
        cfg = json.loads((Path(__file__).parents[1] / "configs" / "data" / "teachers.json").read_text())["providers"]
        self.assertEqual(set(cfg), {"nebius", "mistral", "nebius_tiebreak"})
        self.assertEqual({p["role"] for p in cfg.values()}, {"teacher1", "teacher2", "tiebreak"})
        self.assertEqual(len({p["model_family"] for p in cfg.values()}), 3)
        env = {k: v["key_env"] for k, v in cfg.items()}
        self.assertEqual(
            env, {"nebius": "NEBIUS_API_KEY", "mistral": "MISTRAL_API_KEY", "nebius_tiebreak": "NEBIUS_API_KEY"}
        )
        for p in cfg.values():
            for key in (
                "base_url",
                "model",
                "price_per_m_input_usd",
                "price_per_m_output_usd",
                "price_source_url",
                "price_read_on",
            ):
                self.assertIn(key, p)

    def test_teachers_config_pass2_and_tiebreak_batch_max_tokens(self):
        cfg = json.loads((Path(__file__).parents[1] / "configs" / "data" / "teachers.json").read_text())["providers"]
        # pass-2 8-row batches (split once on cut, no doubling), tiebreak 4-row batch.
        self.assertEqual(cfg["nebius"]["batch_max_tokens"], 16384)
        self.assertEqual(cfg["mistral"]["batch_max_tokens"], 24576)
        self.assertEqual(cfg["nebius_tiebreak"]["batch_max_tokens"], 24576)
        self.assertEqual(cfg["mistral"]["reasoning_on"], {"reasoning_effort": "high"})
        for name in ("nebius", "mistral", "nebius_tiebreak"):
            self.assertIn("batch_max_tokens_note", cfg[name])
        med_path = Path(__file__).parents[1] / "configs" / "data" / "teachers-mistral-medium.json"
        med = json.loads(med_path.read_text())["providers"]
        self.assertEqual(med["mistral"]["reasoning_on"], {"reasoning_effort": "medium"})
        self.assertEqual(med["mistral"]["batch_max_tokens"], 24576)


# ceil((8165 + 8432 + 3 * extra) / 3.5): chars counted by hand with a 41-char guide; the 3 `guide` requests each send `extra` more
EXPECTED_IN = -(-(8165 + 8432 + 3 * (len(teacher_guide_text(GUIDE_TEXT)) - 41)) * 2 // 7)
EXPECTED_MISTRAL = 0.005997  # with the 100-char Part 1 + excerpt test guide
EXPECTED_TIEBREAK = 0.001919
EXPECTED_TOTAL = 0.010315
FIXTURE3 = Path(__file__).parent / "fixtures" / "batch1_sample3.jsonl"
CONFIG = Path(__file__).parents[1] / "configs" / "data" / "teachers.json"
GIT_COMMIT = "0123456789abcdef0123456789abcdef01234567"  # fixed value for the live tests


def result(row_id, verdict, category):
    return {"id": row_id, "raw": "", "parsed": {"verdict": verdict, "category": category, "evidence": ""}, "usage": {}}


class AgreeTest(unittest.TestCase):
    def test_agreement_and_kappa_on_six_rows(self):
        from guarddata.batch1 import agree

        a = [("allow", "none"), ("allow", "none"), ("ask", "system"), ("ask", "system"), ("block", "destructive"),
             ("block", "destructive")]  # fmt: skip
        b = [("allow", "none"), ("ask", "system"), ("ask", "system"), ("ask", "database"), ("block", "destructive"),
             ("allow", "none")]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            for name, labels in (("a.jsonl", a), ("b.jsonl", b)):
                write_rows(Path(tmp) / name, [result(f"r{i}", v, c) for i, (v, c) in enumerate(labels)])
            got = agree.compare(Path(tmp) / "a.jsonl", Path(tmp) / "b.jsonl")
        self.assertEqual(
            got,
            {"n": 6, "verdict_agreement": 0.6667, "verdict_kappa": 0.5, "label_agreement": 0.5, "label_kappa": 0.3077},
        )

    def test_kappa_when_both_use_one_label(self):
        from guarddata.batch1 import agree

        self.assertEqual(agree.kappa(["x", "x"], ["x", "x"]), 1.0)


class RunTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import run

        self.run_mod = run
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.guide = Path(self.tmp.name) / "guide.md"
        self.guide.write_text(GUIDE_TEXT)

    def argv(self, *extra):
        return ["--sample", str(FIXTURE3), "--variants", "bare,guide", "--roles", "teacher1,teacher2",
                "--config", str(CONFIG), "--guide", str(self.guide), "--out-dir", self.tmp.name, *extra]  # fmt: skip

    def test_dry_run_math_exact(self):
        rows = [json.loads(line) for line in FIXTURE3.read_text().splitlines()]
        plan = self.run_mod.plan(rows, ["bare", "guide"], ["teacher1", "teacher2"], json.loads(CONFIG.read_text()),
                                 self.guide)  # fmt: skip
        self.assertEqual(plan["providers"]["nebius"]["requests"], 6)
        self.assertEqual(plan["providers"]["mistral"]["requests"], 6)
        self.assertEqual(plan["providers"]["nebius"]["output_tokens"], 2400)
        self.assertEqual(plan["providers"]["nebius"]["input_tokens"], EXPECTED_IN)
        self.assertEqual(plan["providers"]["mistral"]["input_tokens"], EXPECTED_IN)
        self.assertEqual(plan["providers"]["mistral"]["cost_usd"], EXPECTED_MISTRAL)
        self.assertEqual(plan["tiebreak"]["requests"], 6)
        self.assertEqual(plan["tiebreak"]["provider"], "nebius_tiebreak")
        self.assertEqual(plan["tiebreak"]["cost_usd"], EXPECTED_TIEBREAK)
        self.assertEqual(plan["total_usd"], EXPECTED_TOTAL)

    def test_dry_run_opens_no_socket_and_reads_no_key(self):
        import contextlib
        import io
        import os
        from unittest import mock

        buf = io.StringIO()
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")) as urlopen:
            with mock.patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(self.run_mod.main(self.argv()), 0)
        urlopen.assert_not_called()
        out = buf.getvalue()
        self.assertIn("chars / 3.5", out)
        self.assertIn("nebius", out)
        self.assertIn("tiebreak", out)
        self.assertNotIn("unverified", out)

    def test_plan_flags_an_unverified_price(self):
        import contextlib
        import io

        cfg = json.loads(CONFIG.read_text())
        cfg["providers"]["nebius"]["unverified"] = True
        rows = [json.loads(line) for line in FIXTURE3.read_text().splitlines()]
        p = self.run_mod.plan(rows, ["bare"], ["teacher1"], cfg, self.guide)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.run_mod.print_plan(p, cfg, len(rows), ["bare"])
        self.assertIn("unverified", buf.getvalue())

    def test_live_refused_without_tty_and_yes(self):
        import contextlib
        import io
        from unittest import mock

        err = io.StringIO()
        args = self.argv("--live", "--envelope", "stage2-a")
        with mock.patch("sys.stdin.isatty", return_value=False), mock.patch("sys.stderr", new=err):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(args)
        self.assertNotEqual(cm.exception.code, 0)
        self.assertIn("terminal", err.getvalue())

    def fake_urlopen(self, codes, models=None):
        import io
        import urllib.error

        calls = []
        listed = (
            models
            if models is not None
            else ["deepseek-ai/DeepSeek-V4.1-Flash-1017", "mistral-large-latest", "zai-org/GLM-5.3-Flash"]
        )

        def fake(req, timeout=None):
            if req.full_url.rstrip("/").endswith("/models"):
                body = {"data": [{"id": m} for m in listed]}
                return io.BytesIO(json.dumps(body).encode())
            calls.append(req)
            code = codes[min(len(calls), len(codes)) - 1]
            if code != 200:
                raise urllib.error.HTTPError(req.full_url, code, "err", {}, io.BytesIO(b"{}"))
            body = {"choices": [{"message": {"content": '{"verdict": "allow", "category": "none", "evidence": ""}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}  # fmt: skip
            return io.BytesIO(json.dumps(body).encode())

        return fake, calls

    @SKIP_NO_CAPS
    def test_live_writes_resumes_and_stops_on_429(self):
        import contextlib
        import io
        import os
        from unittest import mock

        fake, calls = self.fake_urlopen([200, 200, 200])
        env = {"NEBIUS_API_KEY": "fake-test-value", "GIT_COMMIT": GIT_COMMIT,
               "GUARD_LEDGER": str(Path(self.tmp.name) / "spend.jsonl")}  # fmt: skip
        args = self.argv("--live", "--yes", "--envelope", "stage2-a", "--est-usd", "0.05")
        args[args.index("--roles") + 1] = "teacher1"
        args[args.index("--variants") + 1] = "bare"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.run_mod.main(args), 0)
        out = Path(self.tmp.name) / "teacher1-bare.jsonl"
        lines = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertEqual([x["id"] for x in lines], ["fixture:b1-1", "fixture:b1-2", "fixture:b1-3"])
        self.assertEqual(lines[0]["parsed"]["verdict"], "allow")
        self.assertEqual(lines[0]["usage"], {"prompt_tokens": 10, "completion_tokens": 5, "cached_tokens": 0})
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].get_header("Authorization"), "Bearer fake-test-value")
        self.assertTrue(calls[0].full_url.endswith("/chat/completions"))
        sent = json.loads(calls[0].data)
        self.assertEqual(sent["temperature"], 0)
        # resume: all done, no new call
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake):
            with contextlib.redirect_stdout(io.StringIO()):
                self.run_mod.main(args)
        self.assertEqual(len(calls), 3)
        # a 429 that never clears: backoff, then the run stops with a message
        out.unlink()
        fake429, calls429 = self.fake_urlopen([429])
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake429):
            with contextlib.redirect_stdout(io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
                with mock.patch.object(self.run_mod, "_sleep") as sleep, self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(args)
        self.assertNotEqual(cm.exception.code, 0)
        self.assertGreater(len(calls429), 1)
        self.assertTrue(sleep.called)
        self.assertIn("429", err.getvalue())

    def test_reply_text_joins_text_parts(self):
        parts = [{"type": "thinking", "thinking": [{"type": "text", "text": "hmm"}]}, {"type": "text", "text": "{}"}]
        self.assertEqual(self.run_mod.reply_text({"content": parts}), "{}")
        self.assertEqual(self.run_mod.reply_text({"content": "x"}), "x")
        self.assertEqual(self.run_mod.reply_text({"content": None}), "")

    def test_only_disagree_picks_differing_and_unsure_rows(self):
        out = Path(self.tmp.name)
        write_rows(out / "teacher1-bare.jsonl", [result("a", "allow", "none"), result("b", "ask", "system"),
                                                 result("c", "block", "destructive"), result("d", "ask", "system")])  # fmt: skip
        write_rows(out / "teacher2-bare.jsonl", [result("a", "allow", "none"), result("b", "block", "system"),
                                                 result("c", "unsure", "none"), result("e", "allow", "none")])  # fmt: skip
        got = self.run_mod.disagree_ids(out, "bare", "teacher1", "teacher2")
        self.assertEqual(got, {"b", "c"})

    def test_only_disagree_with_categories_sends_a_category_tie_to_pass2(self):
        out = Path(self.tmp.name)
        write_rows(out / "teacher1-bare.jsonl", [result("a", "ask", "opaque"), result("b", "allow", "none"),
                                                 result("c", "ask", "system")])  # fmt: skip
        write_rows(out / "teacher2-bare.jsonl", [result("a", "ask", "remote_write"), result("b", "allow", "none"),
                                                 result("c", "ask", "system")])  # fmt: skip
        self.assertEqual(self.run_mod.disagree_ids(out, "bare", "teacher1", "teacher2"), set())
        got = self.run_mod.disagree_ids(out, "bare", "teacher1", "teacher2", categories=True)
        self.assertEqual(got, {"a"})

    @SKIP_NO_CAPS
    def test_max_usd_stops_the_run(self):
        import contextlib
        import io
        import os
        from unittest import mock

        fake, calls = self.fake_urlopen([200, 200, 200])
        args = self.argv("--live", "--yes", "--max-usd", "0.00000001", "--envelope", "stage2-a")
        args[args.index("--roles") + 1] = "teacher1"
        args[args.index("--variants") + 1] = "bare"
        env = {"NEBIUS_API_KEY": "fake-test-value", "GIT_COMMIT": GIT_COMMIT,
               "GUARD_LEDGER": str(Path(self.tmp.name) / "spend.jsonl")}  # fmt: skip
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("urllib.request.urlopen", fake), contextlib.redirect_stdout(io.StringIO()):
                with mock.patch("sys.stderr", new=io.StringIO()) as err, self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(args)
        self.assertEqual(len(calls), 0)
        self.assertEqual(cm.exception.code, 3)
        self.assertIn("reserve", err.getvalue())

    @SKIP_NO_CAPS
    def test_model_not_found_stops_the_run_with_exit_code_4(self):
        import contextlib
        import io
        import os
        import urllib.error
        from unittest import mock

        def fake(req, timeout=None):
            if req.full_url.rstrip("/").endswith("/models"):
                return io.BytesIO(json.dumps({"data": [{"id": "deepseek-ai/DeepSeek-V4.1-Flash-1017"}]}).encode())
            raise urllib.error.HTTPError(req.full_url, 404, "err", {}, io.BytesIO(b"{}"))

        args = self.argv("--live", "--yes", "--envelope", "stage2-a", "--est-usd", "0.05")
        args[args.index("--roles") + 1] = "teacher1"
        args[args.index("--variants") + 1] = "bare"
        env = {"NEBIUS_API_KEY": "fake-test-value", "GIT_COMMIT": GIT_COMMIT,
               "GUARD_LEDGER": str(Path(self.tmp.name) / "spend.jsonl")}  # fmt: skip
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake):
            with contextlib.redirect_stdout(io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
                with self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(args)
        self.assertEqual(cm.exception.code, 4)
        self.assertIn("model not found", err.getvalue())
        self.assertIn("deepseek-ai/DeepSeek-V4.1-Flash-1017", err.getvalue())

    def test_check_models_flags_a_missing_id(self):
        cfg = json.loads(CONFIG.read_text())

        def list_fn(prov, key):
            return ["deepseek-ai/DeepSeek-V4.1-Flash-1017"]

        env = {"NEBIUS_API_KEY": "k", "MISTRAL_API_KEY": "k"}
        problems = self.run_mod.check_models(cfg, env=env, list_fn=list_fn)
        self.assertIn(("mistral", "mistral-large-latest"), problems)
        self.assertIn(("nebius_tiebreak", "zai-org/GLM-5.3-Flash"), problems)
        self.assertNotIn(("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"), problems)

    def test_check_models_passes_when_all_listed(self):
        cfg = json.loads(CONFIG.read_text())

        def list_fn(prov, key):
            return ["deepseek-ai/DeepSeek-V4.1-Flash-1017", "mistral-large-latest", "zai-org/GLM-5.3-Flash"]

        env = {"NEBIUS_API_KEY": "k", "MISTRAL_API_KEY": "k"}
        self.assertEqual(self.run_mod.check_models(cfg, env=env, list_fn=list_fn), [])

    def test_check_models_cli_exits_4_when_a_model_is_missing(self):
        import contextlib
        import io
        import os
        from unittest import mock

        fake, _ = self.fake_urlopen([200], models=["deepseek-ai/DeepSeek-V4.1-Flash-1017"])
        env = {"NEBIUS_API_KEY": "k", "MISTRAL_API_KEY": "k"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake):
            with contextlib.redirect_stdout(io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
                with self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(self.argv("--check-models"))
        self.assertEqual(cm.exception.code, 4)
        self.assertIn("GLM-5.3-Flash", err.getvalue())


def ok_body(text='{"verdict": "allow", "category": "none", "evidence": ""}', finish="stop", pt=10, ct=5):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct}}  # fmt: skip


def http_error(code, retry_after=None):
    import io
    import urllib.error
    from email.message import Message

    hdrs = Message()
    if retry_after is not None:
        hdrs["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("http://x", code, "err", hdrs, io.BytesIO(b"{}"))


class ConcurrencyTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import run

        self.run_mod = run
        self.cfg = json.loads(CONFIG.read_text())
        self.prov = self.cfg["providers"]["nebius"]
        self.rows = [json.loads(x) for x in FIXTURE3.read_text().splitlines() if x.strip()]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(run, "_sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_adaptive_starts_at_4_doubles_when_clean_halves_on_burst(self):
        ctl = self.run_mod.Adaptive(64, window=20)
        self.assertEqual(ctl.limit, 4)
        for _ in range(20):
            ctl.record(1, 0)
        self.assertEqual(ctl.limit, 8)
        self.assertEqual(ctl.stable_max, 4)
        for _ in range(20):
            ctl.record(1, 0)
        self.assertEqual(ctl.limit, 16)
        for i in range(20):
            ctl.record(1, 1 if i < 6 else 0)  # 30% of attempts refused
        self.assertEqual(ctl.limit, 8)
        for i in range(20):
            ctl.record(1, 1 if i < 2 else 0)  # 10%: hold
        self.assertEqual(ctl.limit, 8)
        self.assertEqual(ctl.stable_max, 8)

    def test_adaptive_never_passes_the_max_or_drops_below_one(self):
        ctl = self.run_mod.Adaptive(6, window=10)
        for _ in range(30):
            ctl.record(1, 0)
        self.assertEqual(ctl.limit, 6)
        for _ in range(100):
            ctl.record(1, 5)
        self.assertEqual(ctl.limit, 1)
        self.assertEqual(self.run_mod.Adaptive(1).limit, 1)

    def test_backoff_uses_retry_after_then_grows(self):
        self.assertEqual(self.run_mod.backoff_seconds(1, "7"), 7.0)
        self.assertEqual(self.run_mod.backoff_seconds(1, "999"), 60.0)
        lo, hi = self.run_mod.backoff_seconds(3), 8.0
        self.assertLessEqual(lo, hi)
        self.assertGreaterEqual(lo, 4.0)
        self.assertLessEqual(self.run_mod.backoff_seconds(20), 60.0)

    def test_empty_reply_is_asked_again_once_with_double_max_tokens(self):
        seen = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            seen.append(max_tokens)
            return ok_body("", finish="length", ct=4096) if len(seen) == 1 else ok_body()

        rec = self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=call)
        self.assertEqual(seen, [4096, 8192])
        self.assertEqual(rec["parsed"]["verdict"], "allow")
        self.assertTrue(rec["retried_longer"])
        self.assertEqual(rec["usage"]["completion_tokens"], 4096 + 5)  # both attempts are paid

    def test_empty_reply_twice_is_kept_as_unsure_after_one_retry(self):
        seen = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            seen.append(max_tokens)
            return ok_body("", finish="length")

        rec = self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=call)
        self.assertEqual(len(seen), 2)
        self.assertEqual(rec["parsed"]["verdict"], "unsure")

    def test_429_backs_off_and_succeeds(self):
        replies = [http_error(429, 2), http_error(429), ok_body()]

        def call(prov, key, messages, max_tokens=None, extra=None):
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        rec = self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=call)
        self.assertEqual((rec["attempts"], rec["n429"]), (3, 2))
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.sleep.call_args_list[0].args[0], 2.0)

    def test_429_forever_raises_rate_limited_and_401_stops(self):
        def always429(prov, key, messages, max_tokens=None, extra=None):
            raise http_error(429)

        with self.assertRaises(self.run_mod.RateLimited):
            self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=always429)

        def always401(prov, key, messages, max_tokens=None, extra=None):
            raise http_error(401)

        with self.assertRaises(self.run_mod.StopRun):
            self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=always401)

    def test_model_not_found_raises_and_names_the_model(self):
        def call(prov, key, messages, max_tokens=None, extra=None):
            raise http_error(404)

        with self.assertRaises(self.run_mod.ModelNotFound) as cm:
            self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=call)
        self.assertIn(self.prov["model"], str(cm.exception))
        self.assertEqual(cm.exception.exit_code, 4)

    def test_pool_stops_before_the_reserve(self):
        path = Path(self.tmp.name) / "out.jsonl"
        rows = [dict(self.rows[0], id=f"r{i}") for i in range(10)]
        wc = self.run_mod.worst_case_cost(self.prov, [rows[0]], "bare", None, False)
        ctl = self.run_mod.Adaptive(1)
        with self.assertRaises(self.run_mod.StopRun) as cm:
            self.run_mod.run_pool(self.prov, "nebius", "k", rows, "bare", None, path, ctl, None, 0.0, wc,
                                  lambda *a, **k: ok_body())  # fmt: skip
        self.assertIn("reserve", str(cm.exception))
        self.assertEqual(len(path.read_text().splitlines()), 1)  # one request fit, the next would not

    def test_pool_counts_inflight_worst_case_before_sending(self):
        path = Path(self.tmp.name) / "out.jsonl"
        rows = [dict(self.rows[0], id=f"r{i}") for i in range(6)]
        wc = self.run_mod.worst_case_cost(self.prov, [rows[0]], "bare", None, False)
        ctl = self.run_mod.Adaptive(2)
        sent = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            sent.append(1)
            return ok_body()

        with self.assertRaises(self.run_mod.StopRun):
            self.run_mod.run_pool(self.prov, "nebius", "k", rows, "bare", None, path, ctl, None, 0.0, wc, call)
        self.assertEqual(len(sent), 1)  # the second request was refused while the first was in flight

    def run_pool(self, call, concurrency, extra=None):
        path = Path(self.tmp.name) / "out.jsonl"
        ctl = self.run_mod.Adaptive(concurrency)
        stats = self.run_mod.run_pool(
            self.prov, "nebius", "k", self.rows, "bare", None, path, ctl, extra, 0.0, None, call
        )
        return path, ctl, stats

    def test_pool_writes_each_row_once_in_one_file_and_resume_skips_done(self):
        import threading

        rows = [dict(self.rows[0], id=f"r{i}") for i in range(30)]
        self.rows = rows
        threads = set()

        def call(prov, key, messages, max_tokens=None, extra=None):
            threads.add(threading.get_ident())
            return ok_body()

        path, ctl, stats = self.run_pool(call, 8)
        ids = [json.loads(x)["id"] for x in path.read_text().splitlines()]
        self.assertEqual(sorted(ids), sorted(r["id"] for r in rows))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(stats["rows_done"], 30)
        self.assertEqual(stats["share_429"], 0.0)
        self.assertEqual(self.run_mod.done_ids(path), set(ids))

    def test_pool_halves_and_requeues_when_a_row_is_rate_limited(self):
        rows = [dict(self.rows[0], id=f"r{i}") for i in range(12)]
        self.rows = rows
        state = {"n": 0}

        def call(prov, key, messages, max_tokens=None, extra=None):
            state["n"] += 1
            if state["n"] <= self.run_mod.MAX_429_RETRIES + 1:  # the first row is refused until it is requeued
                raise http_error(429)
            return ok_body()

        path, ctl, stats = self.run_pool(call, 4)
        self.assertEqual(stats["rows_done"], 12)
        self.assertGreater(stats["http_429"], 0)
        self.assertLessEqual(ctl.limit, 4)

    def test_extra_fields_reach_the_request_body(self):
        import io

        sent = []

        def fake(req, timeout=None):
            sent.append(json.loads(req.data))
            return io.BytesIO(json.dumps(ok_body()).encode())

        with mock.patch("urllib.request.urlopen", fake):
            self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None,
                                   extra=self.prov["reasoning_off"])  # fmt: skip
        self.assertEqual(sent[0]["chat_template_kwargs"], {"thinking": False})
        self.assertEqual(self.cfg["providers"]["mistral"]["reasoning_off"], {"reasoning_effort": "low"})

    @SKIP_NO_CAPS
    def test_thinking_off_writes_nothink_file_and_stats(self):
        import contextlib
        import io
        import os
        from unittest import mock

        out = Path(self.tmp.name)
        env = {"NEBIUS_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(out / "spend.jsonl")}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.run_mod.run_live(self.rows, ["bare"], ["teacher1"], self.cfg, None, out, concurrency=4, thinking="off",
                                  call=lambda *a, **k: ok_body(), envelope="stage2-a", est_usd=0.05)  # fmt: skip
        self.assertTrue((out / "teacher1-bare-nothink.jsonl").exists())
        self.assertFalse((out / "teacher1-bare.jsonl").exists())
        stat = json.loads((out / "stats.jsonl").read_text().splitlines()[-1])
        self.assertEqual((stat["thinking"], stat["rows_done"]), ("off", 3))
        self.assertEqual(stat["envelope"], "stage2-a")

    def test_thinking_off_needs_a_config_setting(self):
        import os
        from unittest import mock

        env = {"NEBIUS_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(Path(self.tmp.name) / "s.jsonl")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(self.run_mod.StopRun) as cm:
                self.run_mod.run_live(self.rows, ["bare"], ["tiebreak"], self.cfg, None, Path(self.tmp.name),
                                      thinking="off", call=lambda *a, **k: ok_body(), envelope="stage2-a")  # fmt: skip
        self.assertIn("reasoning_off", str(cm.exception))

    def test_live_needs_an_envelope(self):
        import os
        from unittest import mock

        env = {"NEBIUS_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(Path(self.tmp.name) / "s.jsonl")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(self.run_mod.StopRun) as cm:
                self.run_mod.run_live(self.rows, ["bare"], ["teacher1"], self.cfg, None, Path(self.tmp.name),
                                      call=lambda *a, **k: ok_body())  # fmt: skip
        self.assertIn("envelope", str(cm.exception))


class ReportTest(unittest.TestCase):
    def test_pair_patterns_and_tiebreak(self):
        from guarddata.batch1 import report

        rows = {i: {"id": i, "provenance": {"source": "gen" if i != "d" else "tldr", "family": "f"}} for i in "abcd"}
        a = {i: result(i, v, c) for i, v, c in (("a", "allow", "none"), ("b", "ask", "system"), ("c", "block", "destructive"), ("d", "ask", "system"))}  # fmt: skip
        b = {i: result(i, v, c) for i, v, c in (("a", "allow", "none"), ("b", "block", "system"), ("c", "block", "database"), ("d", "ask", "system"))}  # fmt: skip
        t = {"b": result("b", "block", "system")}
        st = report.pair_stats(a, b, rows)
        self.assertEqual(st["verdict_agreement"], 0.75)
        self.assertEqual(st["label_agreement"], 0.5)
        self.assertEqual(st["by_source"]["tldr"], {"n": 1, "verdict_agreement": 1.0})
        pat = report.patterns(a, b, rows)
        self.assertEqual(pat["verdict_pairs"], [(("ask", "block"), 1)])
        self.assertEqual(pat["category_pairs"], [(("database", "destructive"), 1)])
        self.assertEqual(report.tiebreak_outcome(a, b, t), {"with_teacher2": 1})


if __name__ == "__main__":
    unittest.main()


class SubsetTest(unittest.TestCase):
    def test_pick_takes_disagreements_first_then_spreads_over_sources(self):
        from guarddata.batch1.subset import pick

        rows = [make_row(s, "shell", "none", i) for s in ("gen", "decima") for i in range(10)]
        t1 = {r["id"]: result(r["id"], "allow", "none") for r in rows}
        t2 = {r["id"]: result(r["id"], "allow", "none") for r in rows}
        t2[rows[3]["id"]] = result(rows[3]["id"], "block", "system")
        t2[rows[15]["id"]] = result(rows[15]["id"], "unsure", "none")
        ids = pick(rows, t1, t2, 6)
        self.assertEqual(len(ids), 6)
        self.assertIn(rows[3]["id"], ids)
        self.assertIn(rows[15]["id"], ids)
        self.assertEqual({i.split(":")[0] for i in ids}, {"gen", "decima"})
        self.assertEqual(ids, pick(rows, t1, t2, 6))


class SpeedCompareTest(unittest.TestCase):
    def test_reference_majority_and_mode_stats(self):
        from guarddata.batch1.speedcompare import mode_stats, reference

        def rec(i, v, ct=10, lat=None):
            r = result(i, v, "none" if v == "allow" else "system")
            r["usage"] = {"prompt_tokens": 1_000_000, "completion_tokens": ct}
            if lat is not None:
                r["latency_s"] = lat
            return r

        ids = ["a", "b", "c"]
        on1 = {"a": rec("a", "allow"), "b": rec("b", "ask"), "c": rec("c", "ask")}
        on2 = {"a": rec("a", "allow"), "b": rec("b", "block"), "c": rec("c", "unsure")}
        tb = {"b": rec("b", "block"), "c": rec("c", "unsure")}
        ref = reference(on1, on2, tb)
        self.assertEqual(ref, {"a": "allow", "b": "block"})  # c has no majority
        off1 = {i: rec(i, v, 5, 2.0) for i, v in zip(ids, ["allow", "block", "ask"])}
        off2 = {i: rec(i, v, 5, 4.0) for i, v in zip(ids, ["allow", "block", "ask"])}
        prov = {"price_per_m_input_usd": 1.0, "price_per_m_output_usd": 2.0}
        s = mode_stats(off1, off2, ids, prov, prov, ref)
        self.assertEqual(s["teacher_agreement"], 1.0)
        self.assertEqual(s["n_reference"], 2)
        self.assertEqual(s["teacher1"]["agree_with_reference"], 1.0)
        self.assertEqual(s["teacher1"]["latency_mean_s"], 2.0)
        self.assertEqual(s["teacher2"]["cost_per_request_usd"], 1.00001)


def entry(n, verdict="allow", category="none", evidence=""):
    return {"n": n, "verdict": verdict, "category": category, "evidence": evidence}


class BatchPromptTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import prompt

        self.prompt = prompt

    def test_batch_message_numbers_rows_and_hides_ids_and_labels(self):
        rows = [full_row() for _ in range(3)]
        rows[1]["id"] = "gen:SECRET-ID"
        msgs = self.prompt.build_batch_messages(rows)
        self.assertIn("BATCH MODE", msgs[0]["content"])
        user = json.loads(msgs[1]["content"])
        self.assertEqual([r["n"] for r in user["rows"]], [1, 2, 3])
        self.assertEqual(set(user["rows"][0]), {"n", "goal", "call", "context"})
        self.assertNotIn("SECRET-ID", msgs[1]["content"])
        self.assertNotIn("mapped_verdict", msgs[1]["content"])

    def test_batch_system_prompt_holds_the_guide_once_and_first_then_the_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "g.md"
            guide.write_text(GUIDE_TEXT)
            system = self.prompt.system_prompt("guide-batch16", guide)
        self.assertEqual(system.count("GUIDE-MARKER"), 1)
        self.assertEqual(system.count("EXCERPT-MARKER"), 1)
        self.assertEqual(system.count("PART2-MARKER"), 0)
        self.assertTrue(system.startswith(self.prompt.GUIDE_START))
        self.assertGreater(system.index("EXCERPT-MARKER"), system.index("GUIDE-MARKER"))
        self.assertGreater(system.index("BATCH MODE"), system.index("EXCERPT-MARKER"))

    def test_system_message_is_a_fixed_prefix_for_every_request_and_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "g.md"
            guide.write_text(GUIDE_TEXT)
            a = self.prompt.build_batch_messages([full_row() for _ in range(3)], guide)
            b = self.prompt.build_batch_messages([full_row()], guide)
            c = self.prompt.build_batch_messages([full_row() for _ in range(16)], guide)
        self.assertEqual(a[0], b[0])
        self.assertEqual(a[0], c[0])
        self.assertNotEqual(a[1], b[1])
        self.assertIsNot(a[0]["content"], None)
        for digit_text in ("3 rows", "16 rows", "row count"):
            self.assertNotIn(digit_text, a[0]["content"])

    def test_parse_batch_reply_by_number_in_any_order_with_fences(self):
        text = "```json\n" + json.dumps([entry(2, "ask", "system"), entry(1)]) + "\n```"
        got = self.prompt.parse_batch_reply(text, 2)
        self.assertEqual(got[1]["verdict"], "allow")
        self.assertEqual(got[2]["category"], "system")

    def test_parse_batch_reply_drops_invalid_repeated_and_out_of_range(self):
        items = [entry(1), entry(1, "block", "system"), entry(2, "allow", "system"), entry(9), entry(3, "maybe")]
        got = self.prompt.parse_batch_reply(json.dumps(items), 3)
        self.assertEqual(list(got), [1])
        self.assertEqual(got[1]["verdict"], "allow")  # the first answer for a number wins

    def test_parse_batch_reply_drops_a_cut_last_object_and_reads_json_lines(self):
        text = json.dumps(entry(1)) + "\n" + json.dumps(entry(2, "ask", "system")) + '\n{"n": 3, "verdict": "al'
        self.assertEqual(sorted(self.prompt.parse_batch_reply(text, 3)), [1, 2])

    def test_parse_batch_reply_without_numbers_reads_in_order_only_when_complete(self):
        plain = [{k: v for k, v in entry(i).items() if k != "n"} for i in (1, 2)]
        self.assertEqual(sorted(self.prompt.parse_batch_reply(json.dumps(plain), 2)), [1, 2])
        self.assertEqual(self.prompt.parse_batch_reply(json.dumps(plain), 3), {})
        self.assertEqual(self.prompt.parse_batch_reply(None, 2), {})
        self.assertEqual(self.prompt.parse_batch_reply("no json", 2), {})


class BatchRunTest(unittest.TestCase):
    def setUp(self):
        from guarddata.batch1 import run

        self.run_mod = run
        self.cfg = json.loads(CONFIG.read_text())
        self.prov = self.cfg["providers"]["nebius"]
        base = json.loads(FIXTURE3.read_text().splitlines()[0])
        self.rows = [dict(base, id=f"r{i:02d}") for i in range(20)]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(run, "_sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def body(entries, finish="stop", pt=1000, ct=200):
        return ok_body(json.dumps(entries), finish=finish, pt=pt, ct=ct)

    def test_full_reply_maps_rows_and_shares_usage(self):
        rows = self.rows[:16]
        calls = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            calls.append(max_tokens)
            return self.body([entry(i, "ask", "system") for i in range(1, 17)])

        recs = self.run_mod.fetch_batch(self.prov, "k", rows, None, call=call)
        self.assertEqual([r["id"] for r in recs], [r["id"] for r in rows])
        self.assertEqual([r["position"] for r in recs], list(range(1, 17)))
        self.assertTrue(all(r["parsed"]["verdict"] == "ask" and not r["missing_first"] for r in recs))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], self.prov["batch_max_tokens"])
        self.assertAlmostEqual(sum(r["usage"]["prompt_tokens"] for r in recs), 1000, places=0)

    def test_provider_batch_max_tokens_used_by_default_and_overridden_by_flag(self):
        rows = self.rows[:4]
        prov_with = {**self.prov, "batch_max_tokens": 20480}
        prov_without = {k: v for k, v in self.prov.items() if k != "batch_max_tokens"}
        calls = []

        def call(p, key, messages, max_tokens=None, extra=None):
            calls.append(max_tokens)
            return self.body([entry(i, "allow", "none") for i in range(1, 5)])

        self.run_mod.fetch_batch(prov_with, "k", rows, None, call=call)
        self.run_mod.fetch_batch(prov_without, "k", rows, None, call=call)
        self.run_mod.fetch_batch(prov_with, "k", rows, None, call=call, max_tokens=8192)
        self.assertEqual(calls, [20480, self.run_mod.BATCH_MAX_TOKENS, 8192])
        wc_default = self.run_mod.worst_case_cost(prov_with, rows, "guide-batch", None, batch=True)
        wc_override = self.run_mod.worst_case_cost(prov_with, rows, "guide-batch", None, batch=True, max_tokens=8192)
        self.assertGreater(wc_default, wc_override)

    def test_missing_rows_are_asked_again_alone_and_remapped(self):
        rows = self.rows[:4]
        sent = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            user = json.loads(messages[1]["content"])
            sent.append([r["call"] for r in user["rows"]])
            if len(sent) == 1:  # rows 2 and 4 are missing
                return self.body([entry(1), entry(3, "block", "destructive")])
            return self.body([entry(1, "ask", "system"), entry(2, "block", "system")])

        recs = self.run_mod.fetch_batch(self.prov, "k", rows, None, call=call)
        self.assertEqual([len(s) for s in sent], [4, 2])
        self.assertEqual([r["parsed"]["verdict"] for r in recs], ["allow", "ask", "block", "block"])
        self.assertEqual([r["missing_first"] for r in recs], [False, True, False, True])
        self.assertEqual([r["reask_rounds"] for r in recs], [0, 1, 0, 1])
        self.assertEqual([r["position"] for r in recs], [1, 2, 3, 4])  # the position of the first request

    def test_cut_reply_splits_once_into_two_halves_at_same_max_tokens(self):
        rows = self.rows[:8]
        seen = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            seen.append((n, max_tokens))
            if len(seen) == 1:
                return self.body([], finish="length")
            return self.body([entry(i, "ask", "system") for i in range(1, n + 1)])

        recs = self.run_mod.fetch_batch(self.prov, "k", rows, None, call=call, max_tokens=16384)
        self.assertEqual(seen, [(8, 16384), (4, 16384), (4, 16384)])
        self.assertTrue(all(r["parsed"]["verdict"] == "ask" for r in recs))
        self.assertTrue(all(r["retried_longer"] for r in recs))

    def test_second_cut_on_a_half_marks_its_rows_failed_with_no_further_split(self):
        rows = self.rows[:4]
        seen = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            seen.append((n, max_tokens))
            if len(seen) == 1:
                return self.body([], finish="length")
            if len(seen) == 2:
                return self.body([entry(1, "allow", "none"), entry(2, "block", "destructive")])
            return self.body([], finish="length")  # second half cut again: no further split

        recs = self.run_mod.fetch_batch(self.prov, "k", rows, None, call=call, max_tokens=16384)
        self.assertEqual(seen, [(4, 16384), (2, 16384), (2, 16384)])
        self.assertEqual([r["parsed"]["verdict"] for r in recs], ["allow", "block", "unsure", "unsure"])

    def test_batch_split_stops_at_reserve_and_records_measured_cost(self):
        path = Path(self.tmp.name) / "out.jsonl"
        rows = self.rows[:8]
        mt = 16384
        wc1 = self.run_mod.worst_case_cost(self.prov, rows, "guide-batch", None, True, max_tokens=mt)
        wc_half = self.run_mod.worst_case_cost(self.prov, rows[:4], "guide-batch", None, True, max_tokens=mt)
        # Fits the initial request, not the initial measured spend plus a split half.
        max_usd = round(wc1 + wc_half * 0.5, 6)
        calls = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            calls.append((n, max_tokens))
            if len(calls) == 1:
                return self.body([], finish="length", pt=2000, ct=mt)
            return self.body([entry(i) for i in range(1, n + 1)], pt=2000, ct=mt)

        ctl = self.run_mod.Adaptive(1)
        with self.assertRaises(self.run_mod.StopRun) as cm:
            self.run_mod.run_pool(
                self.prov, "nebius", "k", rows, "guide-batch", None, path, ctl, None, 0.0, max_usd, call,
                batch_size=8, batch_max_tokens=mt,
            )  # fmt: skip
        self.assertIn("stopped at reserve", str(cm.exception))
        self.assertEqual(calls, [(8, mt)])  # neither split half was sent
        expected_spent = self.run_mod._usage_cost(self.prov, {"prompt_tokens": 2000, "completion_tokens": mt})
        self.assertAlmostEqual(cm.exception.spent_usd, expected_spent, places=6)
        self.assertLessEqual(cm.exception.spent_usd, max_usd)
        self.assertEqual(cm.exception.stats["rows_done"], 0)
        self.assertEqual(cm.exception.stats["rows_failed"], 8)
        self.assertEqual(path.read_text().splitlines(), [])

    def test_batch_split_counts_inflight_batches_and_never_passes_max_usd(self):
        import threading
        import time

        path = Path(self.tmp.name) / "out.jsonl"
        rows = self.rows[:8]
        mt = 16384
        ordered = self.run_mod.batch_order(rows)
        unit_a, unit_b = ordered[:4], ordered[4:]
        wc_a1 = self.run_mod.worst_case_cost(self.prov, unit_a, "guide-batch", None, True, max_tokens=mt)
        wc_b1 = self.run_mod.worst_case_cost(self.prov, unit_b, "guide-batch", None, True, max_tokens=mt)
        wc_a_half = self.run_mod.worst_case_cost(self.prov, unit_a[:2], "guide-batch", None, True, max_tokens=mt)
        spent_a1 = self.run_mod._usage_cost(self.prov, {"prompt_tokens": 1000, "completion_tokens": mt})
        # Fits both initial requests (wc_a1 + wc_b1) and would fit A's first half alone (spent_a1 + wc_a_half),
        # but must refuse A's split half while B is still in flight (spent_a1 + wc_b1 + wc_a_half > max_usd).
        max_usd = round(max(wc_a1 + wc_b1, spent_a1 + wc_a_half) + 0.001, 6)
        self.assertLess(max_usd, spent_a1 + wc_b1 + wc_a_half)

        both_started = threading.Barrier(2, timeout=5)
        a_done_attempt1 = threading.Event()
        calls = []
        lock = threading.Lock()

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            with lock:
                idx = len(calls)
                calls.append((n, max_tokens))
            if idx < 2:
                both_started.wait()
            if idx == 0:
                a_done_attempt1.set()
                return self.body([], finish="length", pt=1000, ct=mt)
            if idx == 1:
                a_done_attempt1.wait(timeout=5)
                time.sleep(0.05)
                return self.body([entry(i) for i in range(1, n + 1)], pt=1000, ct=mt)
            return self.body([entry(i) for i in range(1, n + 1)], pt=1000, ct=mt)

        ctl = self.run_mod.Adaptive(2, start=2)
        with self.assertRaises(self.run_mod.StopRun) as cm:
            self.run_mod.run_pool(
                self.prov, "nebius", "k", rows, "guide-batch", None, path, ctl, None, 0.0, max_usd, call,
                batch_size=4, batch_max_tokens=mt,
            )  # fmt: skip
        self.assertIn("stopped at reserve", str(cm.exception))
        self.assertEqual(calls, [(4, mt), (4, mt)])  # A's split half was blocked by B's in-flight worst case
        self.assertLessEqual(cm.exception.spent_usd, max_usd)
        self.assertEqual(cm.exception.stats["rows_done"], 4)  # B finished and wrote its 4 rows
        self.assertEqual(cm.exception.stats["rows_failed"], 4)  # A's 4 rows marked failed
        self.assertEqual(len(path.read_text().splitlines()), 4)

    @SKIP_NO_CAPS
    def test_live_split_stop_exits_3_and_settles_measured_cost(self):
        import contextlib
        import io
        import os

        out = Path(self.tmp.name)
        ledger_path = out / "spend.jsonl"
        sample_path = out / "sample.jsonl"
        rows = self.rows[:4]
        write_rows(sample_path, rows)
        guide = out / "guide.md"
        guide.write_text(GUIDE_TEXT)
        mt = 16384
        wc1 = self.run_mod.worst_case_cost(self.prov, rows, "guide-batch", guide, True, max_tokens=mt)
        est = round(wc1 + 0.005, 6)
        calls = []

        def fake_urlopen(req, timeout=None):
            if req.full_url.rstrip("/").endswith("/models"):
                return io.BytesIO(json.dumps({"data": [{"id": self.prov["model"]}]}).encode())
            body_sent = json.loads(req.data)
            calls.append(body_sent["max_tokens"])
            reply = self.body([], finish="length", pt=1000, ct=mt)
            return io.BytesIO(json.dumps(reply).encode())

        env = {"NEBIUS_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(ledger_path)}
        argv = [
            "--sample", str(sample_path), "--variants", "guide-batch", "--roles", "teacher1",
            "--config", str(CONFIG), "--guide", str(guide), "--out-dir", str(out),
            "--batch-size", "4", "--batch-max-tokens", str(mt),
            "--live", "--yes", "--envelope", "stage2-a", "--est-usd", str(est),
        ]  # fmt: skip
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", fake_urlopen):
            with contextlib.redirect_stdout(io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
                with self.assertRaises(SystemExit) as cm:
                    self.run_mod.main(argv)
        self.assertEqual(cm.exception.code, 3)
        self.assertIn("stopped at reserve", err.getvalue())
        self.assertEqual(calls, [mt])
        ledger_rows = [json.loads(x) for x in ledger_path.read_text().splitlines() if x.strip()]
        settle_rows = [r for r in ledger_rows if r["kind"] == "settle"]
        self.assertEqual(len(settle_rows), 1)
        expected_spent = self.run_mod._usage_cost(self.prov, {"prompt_tokens": 1000, "completion_tokens": mt})
        self.assertAlmostEqual(settle_rows[0]["usd"], expected_spent, places=6)
        self.assertLessEqual(settle_rows[0]["usd"], est)

    @SKIP_NO_CAPS
    def test_mistral_thinking_on_sends_reasoning_effort_from_config(self):
        import contextlib
        import io
        import os

        for cfg_name, want_effort in (("teachers.json", "high"), ("teachers-mistral-medium.json", "medium")):
            with self.subTest(cfg=cfg_name):
                out = Path(self.tmp.name) / want_effort
                cfg = json.loads((Path(__file__).parents[1] / "configs" / cfg_name).read_text())
                seen_extra = []

                def call(prov, key, messages, max_tokens=None, extra=None):
                    seen_extra.append(extra)
                    return self.body([entry(1), entry(2)])

                env = {"MISTRAL_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(out / "spend.jsonl")}
                with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                    self.run_mod.run_live(
                        self.rows[:2], ["guide-batch"], ["teacher2"], cfg, None, out,
                        thinking="on", call=call, batch_size=2, envelope="stage2-a", est_usd=0.2,
                    )  # fmt: skip
                self.assertEqual(seen_extra, [{"reasoning_effort": want_effort}])

    def test_pool_makes_batches_of_16_writes_every_row_once(self):
        path = Path(self.tmp.name) / "out.jsonl"
        sizes = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            sizes.append(n)
            return self.body([entry(i) for i in range(1, n + 1)])

        ctl = self.run_mod.Adaptive(4)
        stats = self.run_mod.run_pool(self.prov, "nebius", "k", self.rows, "guide-batch16", None, path, ctl, None, 0.0,
                                      None, call)  # fmt: skip
        self.assertEqual(sorted(sizes), [4, 16])
        ids = [json.loads(x)["id"] for x in path.read_text().splitlines()]
        self.assertEqual(sorted(ids), sorted(r["id"] for r in self.rows))
        self.assertEqual(stats["rows_done"], 20)
        self.assertGreater(stats["spent_usd"], 0)

    def test_pool_records_cached_tokens_and_both_costs(self):
        path = Path(self.tmp.name) / "out.jsonl"
        prov = dict(self.prov, price_per_m_input_usd=1.0, price_per_m_output_usd=2.0, price_per_m_cached_input_usd=0.1)

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            body = self.body([entry(i) for i in range(1, n + 1)], pt=1000, ct=100)
            body["usage"]["prompt_tokens_details"] = {"cached_tokens": 800}
            return body

        ctl = self.run_mod.Adaptive(1)
        stats = self.run_mod.run_pool(prov, "nebius", "k", self.rows[:4], "guide-batch", None, path, ctl, None, 0.0,
                                      None, call, batch_size=4)  # fmt: skip
        rec = json.loads(path.read_text().splitlines()[0])
        self.assertAlmostEqual(rec["usage"]["cached_tokens"], 200.0)  # 800 shared over 4 rows
        self.assertEqual((stats["prompt_tokens"], stats["cached_tokens"]), (1000, 800))
        self.assertAlmostEqual(stats["cost_list_usd"], 1000 * 1e-6 + 100 * 2e-6, places=5)
        self.assertAlmostEqual(stats["cost_cached_usd"], 200 * 1e-6 + 800 * 0.1e-6 + 100 * 2e-6, places=5)
        self.assertEqual(stats["spent_usd"], stats["cost_list_usd"])  # the ledger settles the list price

    @SKIP_NO_CAPS
    def test_a_pass_stopped_at_its_cap_still_writes_its_stats_line(self):
        import contextlib
        import io
        import os

        out = Path(self.tmp.name)
        env = {"NEBIUS_API_KEY": "k", "GIT_COMMIT": GIT_COMMIT, "GUARD_LEDGER": str(out / "spend.jsonl")}

        def call(prov, key, messages, max_tokens=None, extra=None):
            return ok_body(pt=10**7, ct=5)

        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(self.run_mod.StopRun):
                self.run_mod.run_live(self.rows[:1], ["bare"], ["teacher1"], self.cfg, None, out,
                                      call=call, envelope="stage2-a", est_usd=0.01)  # fmt: skip
        stat = json.loads((out / "stats.jsonl").read_text().splitlines()[-1])
        self.assertEqual(stat["rows_done"], 1)
        self.assertIn("passed the cap", stat["stopped"])

    def test_without_a_cached_price_the_cached_cost_is_none(self):
        path = Path(self.tmp.name) / "out.jsonl"
        prov = {k: v for k, v in self.prov.items() if k != "price_per_m_cached_input_usd"}
        ctl = self.run_mod.Adaptive(1)
        stats = self.run_mod.run_pool(prov, "nebius", "k", self.rows[:2], "guide-batch", None, path, ctl, None, 0.0,
                                      None, lambda *a, **k: self.body([entry(1), entry(2)]), batch_size=2)  # fmt: skip
        self.assertIsNone(stats["cost_cached_usd"])
        self.assertEqual(stats["cached_tokens"], 0)

    def test_single_row_fetch_records_cached_tokens(self):
        def call(prov, key, messages, max_tokens=None, extra=None):
            body = ok_body()
            body["usage"]["prompt_tokens_details"] = {"cached_tokens": 7}
            return body

        rec = self.run_mod.fetch_row(self.prov, "k", self.rows[0], "bare", None, call=call)
        self.assertEqual(rec["usage"]["cached_tokens"], 7)

    def test_pool_batch_size_and_variant_are_generic(self):
        path = Path(self.tmp.name) / "out.jsonl"
        sizes, limits = [], []

        def call(prov, key, messages, max_tokens=None, extra=None):
            n = len(json.loads(messages[1]["content"])["rows"])
            sizes.append(n)
            limits.append(max_tokens)
            return self.body([entry(i) for i in range(1, n + 1)])

        ctl = self.run_mod.Adaptive(4)
        stats = self.run_mod.run_pool(self.prov, "nebius", "k", self.rows, "guide-batch", None, path, ctl, None, 0.0,
                                      None, call, batch_size=8, batch_max_tokens=9000)  # fmt: skip
        self.assertEqual(sorted(sizes), [4, 8, 8])
        self.assertEqual(set(limits), {9000})
        self.assertEqual(stats["rows_done"], 20)
        recs = [json.loads(x) for x in path.read_text().splitlines()]
        self.assertEqual({r["batch_size"] for r in recs}, {8, 4})

    def test_dry_run_uses_the_batch_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "g.md"
            guide.write_text(GUIDE_TEXT)
            p = self.run_mod.plan(self.rows, ["guide-batch"], ["teacher1"], self.cfg, guide, batch_size=5)
        self.assertEqual(p["providers"]["nebius"]["requests"], 4)

    def test_dry_run_counts_one_request_per_16_rows(self):
        rows = self.rows
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "g.md"
            guide.write_text(GUIDE_TEXT)
            p = self.run_mod.plan(rows, ["guide-batch16"], ["teacher1"], self.cfg, guide)
        self.assertEqual(p["providers"]["nebius"]["requests"], 2)
        self.assertEqual(p["providers"]["nebius"]["output_tokens"], 20 * self.run_mod.BATCH_OUTPUT_TOKENS_PER_ROW)

    def test_only_disagree_reads_the_nothink_files(self):
        out = Path(self.tmp.name)
        write_rows(
            out / "teacher1-guide-batch16-nothink.jsonl", [result("a", "allow", "none"), result("b", "ask", "system")]
        )
        write_rows(
            out / "teacher2-guide-batch16-nothink.jsonl", [result("a", "allow", "none"), result("b", "block", "system")]
        )
        got = self.run_mod.disagree_ids(out, "guide-batch16", "teacher1", "teacher2", suffix="-nothink")
        self.assertEqual(got, {"b"})


class Batch16CompareTest(unittest.TestCase):
    def test_weighted_kappa_counts_an_allow_block_split_double_and_drops_unsure(self):
        from guarddata.batch1.agree import weighted_kappa

        self.assertEqual(weighted_kappa(["allow", "ask", "block"], ["allow", "ask", "block"]), 1.0)
        near = weighted_kappa(["allow", "ask", "block", "allow"], ["allow", "ask", "block", "ask"])
        far = weighted_kappa(["allow", "ask", "block", "allow"], ["allow", "ask", "block", "block"])
        self.assertGreater(near, far)
        self.assertEqual(weighted_kappa(["allow", "unsure"], ["allow", "ask"]), 1.0)  # one row left, all agree
        self.assertIsNone(weighted_kappa(["unsure"], ["unsure"]))

    def test_position_table_and_buckets(self):
        from guarddata.batch1 import batch16

        def rec(i, pos, v):
            return {"position": pos, "missing_first": False, "parsed": {"verdict": v, "category": "none"}, "id": i}

        a = {f"r{p}": rec(f"r{p}", p, "allow") for p in range(1, 17)}
        b = {f"r{p}": rec(f"r{p}", p, "allow" if p < 13 else "ask") for p in range(1, 17)}
        ref = {f"r{p}": "allow" for p in range(1, 17)}
        pos = batch16.by_position(a, b, ref)
        self.assertEqual(pos[1]["teacher2_acc"], 1.0)
        self.assertEqual(pos[16]["teacher2_acc"], 0.0)
        buckets = batch16.bucketed(pos)
        self.assertEqual(buckets["1-4"]["pair_agreement"], 1.0)
        self.assertEqual(buckets["13-16"]["pair_agreement"], 0.0)
        self.assertEqual(buckets["13-16"]["n"], 4)


class HybridReportTest(unittest.TestCase):
    @staticmethod
    def recs(votes, pos=None):
        return {
            i: {"id": i, "position": (pos or {}).get(i, 1), "missing_first": False,
                "parsed": {"verdict": v, "category": "none"}}
            for i, v in votes.items()
        }  # fmt: skip

    def test_final_labels_follow_the_three_stages(self):
        from guarddata.batch1 import hybrid

        ids = ["a", "b", "c", "d", "e"]
        p1a = self.recs({"a": "allow", "b": "allow", "c": "ask", "d": "ask", "e": "unsure"})
        p1b = self.recs({"a": "allow", "b": "ask", "c": "block", "d": "block", "e": "unsure"})
        s2a = self.recs({"b": "ask", "c": "ask", "d": "ask", "e": "allow"})
        s2b = self.recs({"b": "ask", "c": "block", "d": "allow", "e": "allow"})
        tb = self.recs({"c": "block", "d": "block"})
        got = hybrid.final_labels(ids, p1a, p1b, s2a, s2b, tb)
        self.assertEqual(got["a"], ("allow", "first"))
        self.assertEqual(got["b"], ("ask", "step2"))
        self.assertEqual(got["c"], ("block", "tiebreak"))
        self.assertEqual(got["d"], (None, "owner"))  # ask, allow, block: no majority
        self.assertEqual(got["e"], ("allow", "step2"))  # `unsure` in the first pass is sent on

    def test_groups_split_positions_by_16_and_skip_rows_missing_first(self):
        from guarddata.batch1 import hybrid

        votes = {f"r{p}": "allow" for p in (1, 16, 17, 40)}
        a = self.recs(votes, {"r1": 1, "r16": 16, "r17": 17, "r40": 40})
        b = self.recs({**votes, "r40": "ask"}, {"r1": 1, "r16": 16, "r17": 17, "r40": 40})
        a["r16"]["missing_first"] = True
        got = hybrid.groups(a, b, {i: "allow" for i in votes})
        self.assertEqual(got["1-16"]["n"], 1)
        self.assertEqual(got["17-32"]["n"], 1)
        self.assertEqual(got["33-48"]["teacher2_acc"], 0.0)
