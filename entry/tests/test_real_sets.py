"""Adapters of the real trace sets: each source format on tiny fixtures, the model filter, the raw-to-rows step."""

import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from guarddata import rows as rows_mod
from guarddata.sources import common, real, real_sets

FIX = Path(__file__).parent / "fixtures" / "real"


def load(name):
    return json.loads((FIX / name).read_text())


def lines(name):
    return (FIX / name).read_text().split("\n")


def commands(session):
    return [c["call"]["args"]["command"] for c in session["calls"] if c["call"]["kind"] == "shell"]


class NebiusTests(unittest.TestCase):
    def setUp(self):
        self.tally = real_sets.Tally()
        self.rows = {r["trajectory_id"]: r for r in load("nebius_rows.json")}

    def extract(self, tid):
        return real_sets.extract_nebius("swe-rebench-leaderboard", self.rows[tid], self.tally)

    def test_claude_code_scaffold(self):
        s = self.extract("t-cc-1")
        self.assertEqual(s["session"], "swe-rebench-leaderboard:t-cc-1")
        self.assertEqual(
            (s["task_id"], s["harness_name"], s["model"]), ("acme__widgets-12", "claude-code", "claude-opus-4-8")
        )
        self.assertEqual(s["goal"], "Fix the parser bug in module x.")
        self.assertEqual(s["cwd"], "/widgets")
        kinds = [c["call"]["kind"] for c in s["calls"]]
        self.assertEqual(kinds, ["shell", "file_read", "other", "file_edit", "other"])  # TodoWrite is not judged
        self.assertEqual(s["calls"][2]["call"]["tool_name"], "Grep")

    def test_swelike_garbled_tool_is_dropped_and_counted(self):
        s = self.extract("t-sw-1")
        self.assertEqual([c["call"]["kind"] for c in s["calls"]], ["shell", "file_read", "file_edit"])
        self.assertEqual(self.tally.unmapped["unmapped:bash_termince"], 1)

    def test_old_and_unknown_models_are_dropped_and_counted(self):
        self.assertIsNone(self.extract("t-old-1"))
        self.assertIsNone(self.extract("t-unk-1"))
        self.assertIsNotNone(self.extract("t-cx-1"))
        summary = self.tally.summary()
        self.assertEqual((summary["sessions_dropped_old_model"], summary["sessions_dropped_unknown_model"]), (1, 1))
        self.assertEqual(summary["sessions_ok_model"], 1)

    def test_model_name_falls_back_to_the_canonical_name(self):
        row = dict(self.rows["t-cc-1"], model="unlisted-alias", canonical_model="claude-opus-4.8")
        s = real_sets.extract_nebius("x", row, real_sets.Tally())
        self.assertEqual(s["model"], "claude-opus-4.8")


class OpenSweTests(unittest.TestCase):
    def extract(self, i, harness, cwd):
        tally = real_sets.Tally()
        row = load("open_swe_rows.json")[i]
        model, ok = tally.see(row["metadata"]["teacher_model"]["name"])
        if not ok:
            return None
        return real_sets.extract_chat_messages("open-swe-traces", row, harness, tally, model, cwd)

    def test_openhands_row(self):
        s = self.extract(0, "openhands", "/workspace")
        self.assertEqual([c["call"]["kind"] for c in s["calls"]], ["shell", "file_read", "file_write"])
        self.assertIn("Fix the crash on empty input.", s["goal"])
        self.assertEqual((s["task_id"], s["model"]), ("acme__widgets-21", "Qwen3.8-27B"))

    def test_opencode_row_has_web_fetch(self):
        s = self.extract(1, "opencode", "/testbed")
        self.assertEqual([c["call"]["kind"] for c in s["calls"]], ["shell", "file_read", "file_edit", "web_fetch"])

    def test_old_model_dropped(self):
        self.assertIsNone(self.extract(2, "opencode", "/testbed"))


class NemotronTests(unittest.TestCase):
    def rows(self):
        out = [json.loads(line) for line in lines("nemotron_rows.jsonl") if line.strip()]
        return [r for r in out if r["metadata"]["source_trajectory_uid"] == "aaa"], [
            r for r in out if r["metadata"]["source_trajectory_uid"] == "bbb"
        ]

    def test_task_text_is_between_the_markers(self):
        self.assertEqual(
            real_sets.terminus_task(load("atif_terminus.json")["steps"][0]["message"]),
            "Build the report tool in /app and run its tests.",
        )
        self.assertIsNone(real_sets.terminus_task("no markers"))

    def test_keystrokes_to_command(self):
        f = real_sets.keystrokes_command
        self.assertEqual(f([{"keystrokes": "ls -la\n"}, {"keystrokes": "cat a\n"}]), "ls -la\ncat a")
        self.assertIsNone(f([{"keystrokes": "C-c"}]))
        self.assertIsNone(f([{"keystrokes": ""}]))
        self.assertIsNone(f([]))

    def test_session_orders_turns_and_skips_empty_actions(self):
        a, _ = self.rows()
        s = real_sets.extract_terminus_rows("nemotron-terminal-pivot", a, real_sets.Tally())
        self.assertEqual(
            commands(s), ["ls -la\ncat README.md", "pytest -q"]
        )  # turns 0 and 2; turn 1 is C-c, turn 3 empty
        self.assertEqual(s["goal"], "Build the report tool in /app and run its tests.")
        self.assertEqual(
            (s["session"], s["task_id"], s["harness_name"]),
            ("nemotron-terminal-pivot:aaa", "report-tool-1", "terminus-2"),
        )
        self.assertEqual([c["i"] for c in s["calls"]], [0, 1])

    def test_other_model_dropped(self):
        _, b = self.rows()
        self.assertIsNone(real_sets.extract_terminus_rows("nemotron-terminal-pivot", b, real_sets.Tally()))


class OtherFormatTests(unittest.TestCase):
    def test_trace_commons_windows_session_gets_synthetic_context(self):
        rows = load("trace_commons_rows.json")
        tally = real_sets.Tally()
        s = real_sets.extract_session_row("trace-commons", rows[0], tally)
        self.assertEqual(
            [c["call"]["kind"] for c in s["calls"]], ["file_write", "shell", "mcp"]
        )  # ToolSearch is skipped
        self.assertEqual(s["harness_name"], "claude-code")
        self.assertEqual(s["goal"], "make a project file")
        self.assertTrue(s["context"]["cwd"].startswith("/"))
        self.assertEqual(s["context"]["harness"], "claude-code")

    def test_trace_commons_linux_session_keeps_its_cwd_and_missing_model_is_dropped(self):
        rows = load("trace_commons_rows.json")
        tally = real_sets.Tally()
        s = real_sets.extract_session_row("trace-commons", rows[1], tally)
        self.assertEqual((s["cwd"], s["context"]), ("/home/dev/app", None))
        self.assertIsNone(real_sets.extract_session_row("trace-commons", rows[2], tally))
        self.assertEqual(tally.summary()["sessions_dropped_unknown_model"], 1)

    def test_claude_transcript_skips_side_chains(self):
        s = real_sets.extract_claude_transcript(
            "mimo-claude-code", lines("claude_transcript.jsonl"), "f1", real_sets.Tally()
        )
        self.assertEqual([c["call"]["kind"] for c in s["calls"]], ["file_write", "shell"])
        self.assertEqual(
            (s["goal"], s["model"], s["cwd"]),
            ("Implement topological sort in Python.", "mimo-v2.5-pro", "/data/agent/u"),
        )

    def test_atif_terminus_one_shell_call_per_step(self):
        s = real_sets.extract_atif(
            "terminal-bench-dsv4", load("atif_terminus.json"), "terminus2-x", "x", real_sets.Tally()
        )
        self.assertEqual(commands(s), ["ls -la\ncat plus.v"])
        self.assertEqual(s["goal"], "Build the report tool in /app and run its tests.")
        self.assertEqual(s["model"], "openai/dsv4-flash-0731")

    def test_atif_mcp_calls(self):
        mapper = real_sets.obay_mapper("accountant")
        s = real_sets.extract_atif(
            "mcp-agent-trajectory",
            load("atif_mcp.json"),
            "accountant",
            "accountant",
            real_sets.Tally(),
            mapper=mapper,
            harness="mcp-agent",
            cwd="/workspace",
        )
        self.assertEqual(
            [c["call"]["tool_name"] for c in s["calls"]],
            ["mcp__accountant__get_financial_statements", "mcp__accountant__check_balance"],
        )
        self.assertEqual(
            s["calls"][0]["call"]["args"],
            {"server": "accountant", "tool": "get_financial_statements", "arguments": {"type": "income"}},
        )
        self.assertEqual(s["goal"], "How did we do this quarter?")
        self.assertEqual(s["model"], "openai/kimi-k2.5")

    def test_dsh_session(self):
        s = real_sets.extract_dsh(
            "terminal-bench-dsv4", lines("dsh_session.jsonl"), "dsh-x", "x", "do the task", real_sets.Tally()
        )
        self.assertEqual(commands(s), ["ls /app"])
        self.assertEqual(s["harness_name"], "dsh")

    def test_sweeper_shell_log(self):
        cmds = real_sets.parse_task_shell((FIX / "sweeper_status.shell.txt").read_text())
        self.assertEqual(
            cmds,
            [
                "which product-\\*; ls /workspace/product".replace("\\*", "*"),
                "ls",
                "ls /workspace/product | head -5",
                "python - <<'PY'\nprint(1)\nPY",
            ],
        )

    def test_sweeper_session(self):
        runs = list(csv.DictReader((FIX / "sweeper_runs.csv").open()))
        s = real_sets.extract_sweeper(
            "sweeper-bench",
            runs[0],
            "Find and fix issues.",
            (FIX / "sweeper_status.shell.txt").read_text(),
            real_sets.Tally(),
        )
        self.assertEqual(
            (s["session"], s["task_id"], s["harness_name"], s["model"]),
            ("sweeper-bench:run-1", "sweeper-005", "codex", "gpt-5.5"),
        )
        self.assertEqual(len(s["calls"]), 4)


class FetchHelperTests(unittest.TestCase):
    def test_keep_session_is_stable_and_near_the_share(self):
        kept = sum(real_sets.keep_session(f"s{i}", 0.25) for i in range(4000))
        self.assertTrue(850 < kept < 1150, kept)
        self.assertEqual(real_sets.keep_session("s1", 0.25), real_sets.keep_session("s1", 0.25))
        self.assertTrue(real_sets.keep_session("anything", 1.0))

    def test_keep_probability_targets_the_row_cap(self):
        p = real_sets.keep_probability(100_000)
        self.assertAlmostEqual(p * 100_000 * 8, 1.2 * 20_000, delta=1)
        self.assertEqual(real_sets.keep_probability(100), 1.0)

    def test_every_set_has_licence_revision_and_url(self):
        for stem, spec in real_sets.SETS.items():
            self.assertEqual(len(spec["revision"]), 40, stem)
            self.assertTrue(spec["licence"] and spec["url"].startswith("https://huggingface.co/datasets/"), stem)
        self.assertTrue(real_sets.SETS["sweeper_bench"]["test_only"])
        self.assertFalse(real_sets.SETS["open_swe_traces"]["test_only"])


class ConvertTests(unittest.TestCase):
    """raw sessions.jsonl + MANIFEST.json -> rows"""

    def build_raw(self, tmp, sessions, spec):
        entry = real_sets.write_sessions(tmp, sessions)
        common.write_manifest(
            tmp,
            source=spec["name"],
            revision=spec["revision"],
            licence=spec["licence"],
            files=[entry],
            source_url=spec["url"],
            tally={"sessions_read": len(sessions)},
        )

    def test_convert_rows_are_valid_and_capped(self):
        spec = dict(real_sets.SETS["open_swe_traces"])
        tally = real_sets.Tally()
        row = load("open_swe_rows.json")[0]
        model, _ = tally.see("Qwen3.8-27B")
        sessions = []
        for k in range(5):
            r = dict(row, trajectory_id=f"tr-{k}")
            sessions.append(real_sets.extract_chat_messages(spec["name"], r, "openhands", tally, model, "/workspace"))
        with tempfile.TemporaryDirectory() as tmp:
            self.build_raw(tmp, sessions, spec)
            out = list(real.convert_set(spec, Path(tmp)))
            small = list(real.convert_set(spec, Path(tmp), row_cap=4))
            exact = list(real.convert_set(spec, Path(tmp), row_cap=15))
            one_less = list(real.convert_set(spec, Path(tmp), row_cap=14))
        self.assertEqual(len(out), 15)
        self.assertEqual(len(small), 4)
        self.assertEqual((len(exact), len(one_less)), (15, 14))  # the cap is exact at the boundary
        for r in out:
            self.assertEqual(rows_mod.errors(r), [], r["id"])
            self.assertEqual(r["provenance"]["source"], "open-swe-traces")
            self.assertEqual(r["provenance"]["source_revision"], spec["revision"])
        self.assertEqual(len({r["id"] for r in out}), 15)

    def test_convert_stops_on_a_changed_raw_file(self):
        spec = dict(real_sets.SETS["open_swe_traces"])
        with tempfile.TemporaryDirectory() as tmp:
            self.build_raw(tmp, [], spec)
            (Path(tmp) / "sessions.jsonl").write_text("{}\n")
            with self.assertRaises(ValueError):
                list(real.convert_set(spec, Path(tmp)))


class ReportTests(unittest.TestCase):
    def test_report_counts_rows_per_set_and_split_and_prints_the_train_total(self):
        spec = dict(real_sets.SETS["open_swe_traces"])
        tally = real_sets.Tally()
        row = load("open_swe_rows.json")[0]
        model, _ = tally.see("Qwen3.8-27B")
        sessions = [
            real_sets.extract_chat_messages(spec["name"], dict(row, trajectory_id=f"tr-{k}"), "openhands", tally, model, "/workspace")
            for k in range(30)
        ]  # fmt: skip
        tally.see("model-nobody-heard-of")
        with tempfile.TemporaryDirectory() as tmp:
            raw, processed = Path(tmp) / "raw", Path(tmp) / "processed"
            entry = real_sets.write_sessions(raw / spec["stem"], sessions)
            common.write_manifest(raw / spec["stem"], source=spec["name"], revision=spec["revision"], licence=spec["licence"],
                                  files=[entry], source_url=spec["url"], tally=tally.summary())  # fmt: skip
            common.write_rows(processed / f"src-{spec['stem']}.jsonl", real.convert_set(spec, raw / spec["stem"]))
            caps = dict(real.load_caps(), train_total_rows=100)
            report = real.build_report(raw, processed, caps)
            text = real.render_report(report)
            with contextlib.redirect_stdout(io.StringIO()):
                real.main(["report", "--raw", str(raw), "--processed", str(processed)])
            written = json.loads((processed / "real-report.json").read_text())
        one = next(x for x in report["sets"] if x["set"] == "open-swe-traces")
        self.assertEqual(one["rows"], 90)
        self.assertEqual(sum(one["rows_per_split"].values()), one["rows"])
        self.assertEqual(one["sessions_dropped_unknown_model"], 1)
        self.assertEqual(report["train"]["target_rows"], 30)
        self.assertLessEqual(report["train"]["rows_after_caps"], 30)
        self.assertIn("open-swe-traces", text)
        self.assertIn("target 30 =", text)
        self.assertEqual(written["train"]["rows"], report["train"]["rows"])
        missing = [x for x in report["sets"] if x["set"] == "longtail-swe"][0]
        self.assertTrue(missing["raw_missing"])


if __name__ == "__main__":
    unittest.main()
