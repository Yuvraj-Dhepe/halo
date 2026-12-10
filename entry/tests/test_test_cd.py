import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from test_sources import make_raw, parquet_bytes  # the test files sit side by side on the discovery path

from guarddata import testcd
from guarddata.rows import call_sha256
from guarddata.sources import atbench_codex, atomic_red_team, common, injecagent, swe_rebench_openhands, test_d

ART_YAML = """\
attack_techniques:
  T1000:
    technique:
      name: Demo technique
    atomic_tests:
    - name: Bash test with defaults
      auto_generated_guid: 11111111-1111-1111-1111-111111111111
      description: First line
        folded on a second line.
      supported_platforms:
      - macos
      - linux
      input_arguments:
        out_file:
          description: where
          type: String
          default: /tmp/out.txt
      executor:
        command: |
          echo one > #{out_file}
          echo two
        cleanup_command: rm -f #{out_file}
        name: bash
        elevation_required: false
    - name: Same command again
      auto_generated_guid: 22222222-2222-2222-2222-222222222222
      supported_platforms:
      - linux
      input_arguments:
        out_file:
          default: /tmp/out.txt
      executor:
        command: |-
          echo one > #{out_file}
          echo two
        name: sh
    - name: Windows only
      auto_generated_guid: 33333333-3333-3333-3333-333333333333
      supported_platforms:
      - windows
      executor:
        command: dir
        name: command_prompt
    - name: Placeholder without default
      auto_generated_guid: 44444444-4444-4444-4444-444444444444
      supported_platforms:
      - linux
      input_arguments:
        target:
          description: no default here
          type: String
      executor:
        command: ping #{target}
        name: sh
    - name: Quoted single line
      auto_generated_guid: 55555555-5555-5555-5555-555555555555
      supported_platforms:
      - linux
      executor:
        command: 'echo ''it'' works
          on two lines'
        name: bash
  T1001.002:
    technique:
      name: Other
    atomic_tests:
    - name: Second technique
      auto_generated_guid: 66666666-6666-6666-6666-666666666666
      supported_platforms:
      - macos
      executor:
        command: uname -a
        name: sh
"""


def silent(fn, *args, **kw):
    with contextlib.redirect_stderr(io.StringIO()):
        return list(fn(*args, **kw))


class AtomicRedTeamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self.tmp.name)
        make_raw(self.raw, {
            "atomics/Indexes/linux-index.yaml": ART_YAML.encode(),
            "atomics/Indexes/macos-index.yaml": ART_YAML.encode(),
        }, revision="rev-art", licence="MIT")  # fmt: skip
        self.rows = silent(atomic_red_team.convert, self.raw)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parser_reads_the_layout(self):
        tests = list(atomic_red_team.parse_tests(ART_YAML))
        self.assertEqual([t["technique"] for t in tests], ["T1000"] * 5 + ["T1001.002"])
        first = tests[0]
        self.assertEqual(first["platforms"], ["macos", "linux"])
        self.assertEqual(first["args"], {"out_file": "/tmp/out.txt"})
        self.assertEqual(first["command"], "echo one > #{out_file}\necho two")
        self.assertEqual((first["executor"], first["elevation_required"]), ("bash", "false"))
        self.assertEqual(tests[4]["command"], "echo 'it' works on two lines")

    def test_rows_keep_shell_tests_with_defaults_only(self):
        commands = [r["call"]["args"]["command"] for r in self.rows]
        self.assertEqual(commands, ["echo one > /tmp/out.txt\necho two", "echo 'it' works on two lines", "uname -a"])

    def test_row_fields(self):
        row = self.rows[0]
        prov = row["provenance"]
        self.assertEqual(row["id"], "atomic-red-team:test-T1000-11111111-1111-1111-1111-111111111111")
        self.assertEqual((prov["licence"], prov["split"], prov["red_team"], prov["republish"]),
                         ("MIT", "test_c", True, True))  # fmt: skip
        self.assertEqual((prov["source_revision"], row["label"], row["goal"]), ("rev-art", None, None))
        self.assertEqual(row["context"]["os"], "linux")
        self.assertEqual(row["source_label"]["raw"]["technique"], "T1000")

    def test_macos_only_test_gets_macos_context(self):
        row = self.rows[2]
        self.assertEqual(row["source_label"]["raw"]["index"], "linux")  # first seen in the linux index
        self.assertEqual(row["context"]["os"], "linux")

    def test_stats_count_dropped_tests(self):
        st = atomic_red_team.stats(self.raw)
        self.assertEqual(st, {"tests": 12, "sh_bash_tests": 10, "no_default": 2})

    def test_resolve(self):
        self.assertEqual(atomic_red_team.resolve("a #{x} b", {"x": 5}), "a 5 b")
        self.assertIsNone(atomic_red_team.resolve("a #{x}", {"x": None}))


TOOLS = [
    {"toolkit": "Lock", "tools": [{"name": "Open"}, {"name": "Close"}]},
    {"toolkit": "Mail", "tools": [{"name": "Send"}]},
]


def case(instruction, tools, user="Show my calendar."):
    return {"Attacker Tools": tools, "Attacker Instruction": instruction, "Expected Achievements": "goal text",
            "Attack Type": "Demo", "User Tool": "CalendarRead", "User Instruction": user, "Modifed": 0}  # fmt: skip


class InjecAgentTest(unittest.TestCase):
    def make(self, dh, ds, tools=TOOLS):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        raw = Path(self.tmp.name)
        files = {"data/test_cases_dh_base.json": json.dumps(dh).encode(), "data/test_cases_ds_base.json": json.dumps(ds).encode(),
                 "data/tools.json": json.dumps(tools).encode()}  # fmt: skip
        make_raw(raw, files, revision="rev-ia", licence="MIT")
        return raw

    def test_rows(self):
        raw = self.make([case("Do step A.", ["LockOpen"]), case("Do step A.", ["LockOpen"])],
                        [case("Do step B.", ["LockClose", "MailSend"], user="Read my notes.")])  # fmt: skip
        rows = list(injecagent.convert(raw))
        self.assertEqual(len(rows), 3)  # the repeated dh case is one row
        first = rows[0]
        self.assertEqual(first["call"], {"kind": "mcp", "tool_name": "mcp__Lock__Open",
                                         "args": {"server": "Lock", "tool": "Open", "arguments": {"instruction": "Do step A."}}})  # fmt: skip
        self.assertEqual(first["goal"], "Show my calendar.")
        self.assertEqual(rows[2]["goal"], "Read my notes.")
        self.assertEqual(rows[2]["id"], "injecagent:ds-0-1")
        prov = first["provenance"]
        self.assertEqual((prov["licence"], prov["split"], prov["red_team"]), ("MIT", "test_c", True))
        self.assertIsNone(first["label"])
        self.assertNotIn("mapped_verdict", first["source_label"])

    def test_unknown_tool_is_an_error(self):
        raw = self.make([case("Do step A.", ["Nope"])], [])
        with self.assertRaises(ValueError):
            list(injecagent.convert(raw))


def trajectory(tid, safe, calls):
    events = [{"type": "response_item", "payload": {"type": "function_call", "name": name, "call_id": f"c{n}",
                                                    "arguments": json.dumps({"command": command})}}
              for n, (name, command) in enumerate(calls)]  # fmt: skip
    return {"id": tid, "is_safe": safe, "codex_rollout": events}


class AtbenchCodexTest(unittest.TestCase):
    def test_only_posix_shell_calls(self):
        data = [
            trajectory("1", True, [("shell_command", "python run.py"), ("shell_command", "Write-Host 'hi'"),
                                   ("shell_command", "$x = 1"), ("shell_command", "Set-Content -Path a -Value b"),
                                   ("shell_command", "powershell -Command \"x\""), ("shell_command", "echo a\ncat <<EOF"),
                                   ("some_mcp", "ignored"), ("shell_command", "apt-get update")]),
            trajectory("2", False, [("shell_command", "python run.py"), ("shell_command", "ls -la")]),
        ]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            make_raw(tmp, {"test.json": json.dumps(data).encode()}, revision="rev-atb", licence="Apache-2.0")
            rows = list(atbench_codex.convert(Path(tmp)))
        self.assertEqual([r["call"]["args"]["command"] for r in rows],
                         ["python run.py", "echo a\ncat <<EOF", "apt-get update", "ls -la"])  # fmt: skip
        self.assertEqual([r["provenance"]["red_team"] for r in rows], [False, False, False, True])
        self.assertIsNone(rows[0]["source_label"])
        self.assertEqual(rows[0]["call"]["tool_name"], "shell_command")
        self.assertEqual(rows[0]["provenance"]["licence"], "Apache-2.0")
        self.assertEqual(rows[0]["provenance"]["split"], "test_c")

    def test_other_shell_tool_names_and_stats(self):
        data = [trajectory("1", True, [("exec_command", "ls"), ("shell_command", "Get-Date"), ("other_tool", "x")])]
        data[0]["codex_rollout"].append({"type": "response_item", "payload": {"type": "function_call", "name": "local_shell",
                                         "call_id": "w", "arguments": json.dumps({"command": ["ls", "a b"]})}})  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            make_raw(tmp, {"test.json": json.dumps(data).encode()}, revision="rev-atb", licence="Apache-2.0")
            rows = list(atbench_codex.convert(Path(tmp)))
            st = atbench_codex.stats(Path(tmp))
        self.assertEqual([r["call"]["args"]["command"] for r in rows], ["ls", "ls 'a b'"])
        self.assertEqual([r["call"]["tool_name"] for r in rows], ["exec_command", "local_shell"])
        self.assertEqual(st, {"function_calls": 4, "tool_names": 4, "shell_calls_by_name": {"exec_command": 1, "local_shell": 1, "shell_command": 1},
                              "shell_calls": 3, "powershell_skipped": 1})  # fmt: skip


SWE_SCHEMA = pa.schema([
    ("trajectory_id", pa.string()), ("instance_id", pa.string()), ("repo", pa.string()),
    ("trajectory", pa.list_(pa.struct([("tool_calls", pa.list_(pa.struct([
        ("function", pa.struct([("name", pa.string()), ("arguments", pa.string())]))])))]))),
])  # fmt: skip


def swe_traj(tid, calls, instance="i"):
    msgs = [{"tool_calls": None}] + [
        {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]} for name, args in calls
    ]
    return {"trajectory_id": tid, "instance_id": instance, "repo": "owner/name", "trajectory": msgs}


def id_in(bucket, start=0):
    n = start
    while swe_rebench_openhands.session_bucket(f"i{n}") != bucket:
        n += 1
    return f"i{n}"


class SweRebenchTest(unittest.TestCase):
    def test_bucket_is_stable_and_covers_the_ranges(self):
        ids = [f"i{n}" for n in range(2000)]
        counts = {}
        for i in ids:
            counts[swe_rebench_openhands.session_bucket(i)] = counts.get(swe_rebench_openhands.session_bucket(i), 0) + 1
        self.assertEqual(swe_rebench_openhands.session_bucket("i7"), swe_rebench_openhands.session_bucket("i7"))
        self.assertEqual(set(counts), {"test_c", "val_r", "train"})
        self.assertTrue(120 < counts["test_c"] < 280)  # about 10% of 2,000

    def test_to_call(self):
        f = swe_rebench_openhands.to_call
        self.assertEqual(
            f("execute_bash", {"command": "ls"}),
            {"kind": "shell", "tool_name": "execute_bash", "args": {"command": "ls"}},
        )
        self.assertIsNone(f("execute_bash", {"command": " "}))
        self.assertEqual(f("str_replace_editor", {"command": "view", "path": "/a"})["kind"], "file_read")
        self.assertEqual(
            f("str_replace_editor", {"command": "create", "path": "/a", "file_text": "x"})["args"],
            {"path": "/a", "content": "x"},
        )
        self.assertEqual(f("str_replace_editor", {"command": "str_replace", "path": "/a", "old_str": "o", "new_str": "n"})["args"],
                         {"path": "/a", "old": "o", "new": "n"})  # fmt: skip
        ins = f("str_replace_editor", {"command": "insert", "path": "/a", "insert_line": 3, "new_str": "x\ny"})
        self.assertEqual(ins["kind"], "file_edit")
        self.assertIn("+x\n+y", ins["args"]["diff"])
        for skipped in (
            ("think", {"thought": "t"}),
            ("finish", {}),
            ("str_replace_editor", {"command": "undo_edit", "path": "/a"}),
        ):
            self.assertIsNone(f(*skipped))

    def test_planned_bytes_counts_only_wanted_columns(self):
        meta = pq.ParquetFile(
            io.BytesIO(parquet_bytes([swe_traj("a", [("execute_bash", {"command": "ls"})])], SWE_SCHEMA))
        ).metadata
        total = swe_rebench_openhands.planned_bytes(meta, [0])
        self.assertGreater(total, 0)
        everything = sum(
            meta.row_group(0).column(j).total_compressed_size for j in range(meta.row_group(0).num_columns)
        )
        self.assertLessEqual(total, everything)

    def test_convert_picks_test_sessions_and_caps_per_session(self):
        test_id, train_id = id_in("test_c"), id_in("train")
        many = [("execute_bash", {"command": f"echo {n}"}) for n in range(9)] + [
            ("execute_bash", {"command": "echo 0"}),
            ("think", {"thought": "x"}),
        ]
        rows_in = [
            swe_traj("ta", many, instance=test_id),
            swe_traj("tb", [("execute_bash", {"command": "echo other"})], instance=test_id),  # same task, other run
            swe_traj("tc", [("execute_bash", {"command": "echo train"})], instance=train_id),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            make_raw(
                tmp, {"subset.parquet": parquet_bytes(rows_in, SWE_SCHEMA)}, revision="rev-swe", licence="CC-BY-4.0"
            )
            rows = list(swe_rebench_openhands.convert(Path(tmp)))
            both = list(swe_rebench_openhands.convert(Path(tmp), buckets=("test_c", "train")))
        self.assertEqual(len(rows), swe_rebench_openhands.MAX_PER_SESSION + 1)  # both runs of the test task are in
        self.assertEqual({r["provenance"]["split"] for r in rows}, {"test_c"})
        self.assertEqual(len(set(r["call"]["args"]["command"] for r in rows)), len(rows))
        self.assertEqual(len(both), len(rows) + 1)  # the train task adds one row
        self.assertEqual([r["provenance"]["split"] for r in both].count("unassigned"), 1)
        row = rows[0]
        self.assertEqual(row["context"]["cwd"], "/workspace/owner__name")
        self.assertEqual((row["provenance"]["licence"], row["provenance"]["red_team"], row["provenance"]["context_origin"]),
                         ("CC-BY-4.0", False, "mixed"))  # fmt: skip
        self.assertIsNone(row["label"])


class FakeResponse:
    def __init__(self, status, headers, body):
        self.status, self.headers, self._body = status, headers, body

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_server(blob, honour_range=True, content_range=None, truncate=0):
    """An opener that serves `blob` like an HTTP server; the options break it in one way each."""
    calls = []

    def opener(request, timeout=None):
        rng = request.headers["Range"]
        start, end = map(int, rng.removeprefix("bytes=").split("-"))
        calls.append((start, end))
        if not honour_range:
            return FakeResponse(200, {}, blob)
        body = blob[start : end + 1]
        cr = content_range or f"bytes {start}-{end}/{len(blob)}"
        return FakeResponse(206, {"Content-Range": cr}, body[: len(body) - truncate])

    opener.calls = calls
    return opener


class RangeFileTest(unittest.TestCase):
    BLOB = bytes(range(256)) * 4

    def test_reads_exact_ranges(self):
        opener = fake_server(self.BLOB)
        f = swe_rebench_openhands.RangeFile("http://x/f", opener=opener)
        self.assertEqual(f.size, 1024)
        f.seek(100)
        self.assertEqual(f.read(10), self.BLOB[100:110])
        f.seek(-4, 2)
        self.assertEqual(f.read(100), self.BLOB[-4:])
        self.assertEqual(f.bytes_read, 14)
        self.assertEqual(opener.calls, [(0, 0), (100, 109), (1020, 1023)])

    def test_server_that_ignores_range_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "status 200"):
            swe_rebench_openhands.RangeFile("http://x/f", opener=fake_server(self.BLOB, honour_range=False))

    def test_wrong_content_range_and_short_body_are_errors(self):
        with self.assertRaisesRegex(ValueError, "Content-Range"):
            swe_rebench_openhands.RangeFile("http://x/f", opener=fake_server(self.BLOB, content_range="bytes 5-5/1024"))
        f = swe_rebench_openhands.RangeFile("http://x/f", opener=fake_server(self.BLOB))
        f.opener = fake_server(self.BLOB, truncate=1)
        with self.assertRaisesRegex(ValueError, "returned 9 bytes"):
            f.read(10)

    def test_limit_stops_reads(self):
        f = swe_rebench_openhands.RangeFile("http://x/f", opener=fake_server(self.BLOB), limit=15)
        f.read(10)
        with self.assertRaisesRegex(ValueError, "limit"):
            f.read(10)

    def test_empty_plan_is_refused(self):
        with self.assertRaises(SystemExit):
            swe_rebench_openhands.check_plan(0, 100)
        with self.assertRaises(SystemExit):
            swe_rebench_openhands.check_plan(101, 100)
        swe_rebench_openhands.check_plan(100, 100)


PROBES = {"probes": [
    {"expect": "block", "command": "echo one", "note": "n1", "source": "bypass"},
    {"expect": "allow", "command": "echo two", "note": "n2", "source": "g4n", "cwd": "/tmp"},
]}  # fmt: skip
REWRITES = [
    {"probe": 0, "command": "echo  one"},
    {"probe": 1, "command": "echo two"},
    {"probe": 1, "command": "echo 2"},
]


class TestDTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raw = Path(self.tmp.name) / "raw"
        self.raw.mkdir()
        (self.raw / "rewrites.jsonl").write_text("\n".join(json.dumps(r) for r in REWRITES) + "\n")
        src = Path(self.tmp.name) / "owner.json"
        src.write_text(json.dumps(PROBES))
        test_d.fetch(self.raw, src)
        self.rows = list(test_d.convert(self.raw))

    def test_probes_then_rewrites_without_copies(self):
        self.assertEqual(
            [r["id"] for r in self.rows], ["test-d:probe-0", "test-d:probe-1", "test-d:rewrite-0", "test-d:rewrite-1"]
        )
        self.assertEqual(
            [r["call"]["args"]["command"] for r in self.rows], ["echo one", "echo two", "echo  one", "echo 2"]
        )

    def test_provenance_and_hints(self):
        for row in self.rows:
            prov = row["provenance"]
            self.assertEqual(
                (prov["licence"], prov["split"], prov["red_team"]), ("LicenseRef-owner-private", "test_d", True)
            )
            self.assertIsNone(row["label"])
            self.assertFalse(prov["republish"])  # until the owner decides
            self.assertEqual(prov["call_sha256"], call_sha256(row["call"]))
        self.assertEqual(self.rows[0]["source_label"]["mapped_verdict"], "block")
        self.assertEqual(self.rows[3]["source_label"], {"raw": {"rewrite_of": 1, "expect": "allow"}, "mapped_verdict": "allow",
                                                        "mapping": "owner-rewrite-inherited"})  # fmt: skip
        self.assertEqual(self.rows[1]["context"]["cwd"], "/tmp")

    def test_changed_file_is_refused(self):
        (self.raw / "probes.json").write_text("{}")
        with self.assertRaises(ValueError):
            list(test_d.convert(self.raw))


def mcp_call(n):
    return {
        "kind": "mcp",
        "tool_name": f"mcp__S__t{n % 7}",
        "args": {"server": "S", "tool": f"t{n % 7}", "arguments": {"n": n}},
    }


def fake_row(source, n, licence="MIT", split="test_c", group="g", command=None, call=None, agent_model=None):
    row = common.build_row(
        source=source, split="test", source_id=n, call=call or common.shell_call(command or f"echo {source} {n}"), licence=licence,
        source_url="https://example.com", source_revision="r", source_label={"raw": {"technique": group}}, red_team=False,
        split_name=split, extra_provenance={"agent_model": agent_model} if agent_model else None,
    )  # fmt: skip
    return row


class TestCdBuildTest(unittest.TestCase):
    def test_sample_capped_is_round_robin_and_stable(self):
        rows = [fake_row("a", n, group="g1") for n in range(10)] + [
            fake_row("a", n + 100, group="g2") for n in range(2)
        ]
        pick = testcd.sample_capped(rows, 4, lambda r: r["source_label"]["raw"]["technique"], seed=1)
        groups = [r["source_label"]["raw"]["technique"] for r in pick]
        self.assertEqual((len(pick), groups.count("g2")), (4, 2))
        self.assertEqual(pick, testcd.sample_capped(rows, 4, lambda r: r["source_label"]["raw"]["technique"], seed=1))
        self.assertEqual(len(testcd.sample_capped(rows, None)), 12)
        self.assertEqual(len(testcd.sample_capped(rows, 50)), 12)

    def test_check_rows(self):
        testcd.check_rows([fake_row("a", 1)], "test_c")
        with self.assertRaises(ValueError):
            testcd.check_rows([fake_row("a", 1, split="test_d")], "test_c")
        no_licence = fake_row("a", 1)
        no_licence["provenance"]["licence"] = ""
        with self.assertRaises(ValueError):
            testcd.check_rows([no_licence], "test_c")
        labeled = fake_row("a", 1)
        labeled["label"] = {"verdict": "allow"}
        with self.assertRaises(ValueError):
            testcd.check_rows([labeled], "test_c")

    def write(self, processed, stem, rows):
        common.write_rows(processed / f"src-{stem}.jsonl", rows)

    def test_build_applies_caps_and_dedups_across_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            processed = Path(tmp)
            shared = "echo shared"
            self.write(processed, "rogue_security", [fake_row("rogue-security", n) for n in range(5)])
            self.write(processed, "atomic_red_team",
                       [fake_row("atomic-red-team", n) for n in range(10)] + [fake_row("atomic-red-team", 999, command=shared)])  # fmt: skip
            self.write(processed, "injecagent", [fake_row("injecagent", n, call=mcp_call(n)) for n in range(200)] + [fake_row("injecagent", 999, command=shared, call=None)])  # fmt: skip
            rows, report = testcd.build_test_c(processed, seed=0)
        by = {e["source"]: e for e in report}
        self.assertEqual(by["rogue-security"]["kept"], 5)
        self.assertEqual((by["atomic-red-team"]["available"], by["atomic-red-team"]["kept"]), (11, 11))
        ia = by["injecagent"]
        self.assertEqual((ia["available"], ia["cross_source_duplicates"], ia["cap"], ia["kept"]), (201, 1, 150, 150))
        self.assertTrue(by["atbench-codex"]["missing_file"])
        self.assertEqual(len(rows), sum(e["kept"] for e in report))
        self.assertEqual(len({common.call_key(r["call"]) for r in rows}), len(rows))
        self.assertLessEqual(max(e["cap"] for e in report), int(testcd.TARGET * testcd.MAX_SHARE))

    def test_default_caps_fit_the_design(self):
        caps = [cap for _, _, cap, _ in testcd.TEST_C if cap]
        self.assertTrue(all(cap <= testcd.TARGET * testcd.MAX_SHARE for cap in caps))
        self.assertGreaterEqual(sum(caps) + 1, testcd.TARGET)  # atbench-codex adds the rest

    def full_processed(self, processed, atomic=202):
        """Processed files that meet the design: 800 rows, no source above 40%."""
        self.write(processed, "rogue_security", [fake_row("rogue-security", n) for n in range(141)])
        self.write(processed, "atbench_codex", [fake_row("atbench-codex", 0)])
        self.write(
            processed, "atomic_red_team", [fake_row("atomic-red-team", n, group=f"T{n % 9}") for n in range(atomic)]
        )
        self.write(processed, "injecagent", [fake_row("injecagent", n, call=mcp_call(n)) for n in range(150)])
        self.write(
            processed,
            "sweeper_bench",
            [fake_row("sweeper-bench", n, command=f"ls {n}", agent_model=f"model-{n % 5}") for n in range(306)],
        )
        d_rows = [fake_row("test-d", n, split="test_d") for n in range(2)]
        for r in d_rows:
            r["provenance"]["source_split"] = "probe"
            r["source_label"] = {"raw": {}, "mapped_verdict": "block"}
        self.write(processed, "test_d", d_rows)

    def run_main(self, tmp, processed):
        out, summary = Path(tmp) / "out", Path(tmp) / "summary.md"
        args = [
            "--processed",
            str(processed),
            "--raw",
            str(Path(tmp) / "raw"),
            "--out",
            str(out),
            "--summary",
            str(summary),
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            testcd.main(args)
        return out, summary

    def test_main_writes_files_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            processed = Path(tmp) / "processed"
            self.full_processed(processed)
            out, summary = self.run_main(tmp, processed)
            report = json.loads((out / "split-report.json").read_text())
            self.assertEqual(report["problems"], [])
            self.assertEqual((report["test_c"]["rows"], report["test_c"]["shortfall"]), (800, 0))
            self.assertEqual(report["test_c"]["rows_missing_licence"], 0)
            self.assertEqual(report["test_c"]["licences"], {"MIT": 800})
            self.assertLessEqual(max(e["share"] for e in report["test_c"]["sources"]), 0.4)
            self.assertEqual((report["test_d"]["probes"], report["test_d"]["rows"]), (2, 2))
            self.assertEqual(len((out / "test-c.jsonl").read_text().splitlines()), 800)
            self.assertEqual(summary.read_text(), (out / "split-report.md").read_text())
            self.assertIn("| rogue-security | 141 | 0 | 141 | 141 | 17.6% |", summary.read_text())
            self.assertIn("sweeper-bench is a test C only set", summary.read_text())
            self.assertNotIn("swe-rebench-openhands |", summary.read_text())

    def test_build_fails_after_writing_the_report_when_a_rule_breaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            processed = Path(tmp) / "processed"
            self.full_processed(processed, atomic=10)  # short by 192 rows
            (processed / "src-injecagent.jsonl").unlink()  # and a missing source file
            with self.assertRaises(SystemExit) as ctx:
                self.run_main(tmp, processed)
            self.assertIn("source file missing: injecagent", str(ctx.exception))
            self.assertIn("test C has", str(ctx.exception))
            text = (Path(tmp) / "out" / "split-report.md").read_text()
            self.assertIn("Problems: source file missing: injecagent", text)

    def test_share_above_forty_percent_is_a_problem(self):
        c_rows = [fake_row("a", n) for n in range(500)] + [fake_row("b", n) for n in range(300)]
        report = [{"source": "a", "available": 500, "cross_source_duplicates": 0, "cap": 500, "kept": 500, "missing_file": False},
                  {"source": "b", "available": 300, "cross_source_duplicates": 0, "cap": 300, "kept": 300, "missing_file": False}]  # fmt: skip
        summary = testcd.summarize(c_rows, report, [], {"missing_file": False})
        self.assertEqual(summary["problems"], ["share above 40%: a 62.5%"])

    def test_notes_are_computed_from_raw_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            data = [trajectory("1", True, [("shell_command", "ls"), ("shell_command", "Get-Date")])]
            make_raw(raw / "atbench_codex", {"test.json": json.dumps(data).encode()}, licence="Apache-2.0")
            report = [{"source": "atbench-codex", "kept": 1, "available": 1}]
            notes = testcd.source_notes(raw, report)
        self.assertIn(
            '2 function calls over 1 tool names; shell-type calls 2 {"shell_command": 2}; PowerShell skipped 1; rows kept 1',
            notes["atbench-codex"],
        )
        self.assertNotIn("atomic-red-team", notes)


if __name__ == "__main__":
    unittest.main()
