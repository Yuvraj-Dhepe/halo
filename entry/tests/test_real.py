"""Real-session core: model filter, tool mapping, goal cut, split, allow list, caps, loader."""

import json
import tempfile
import unittest
from pathlib import Path

from guarddata import rows as rows_mod
from guarddata.sources import model_release, real

FIX = Path(__file__).parent / "fixtures" / "real"
CAPS = json.loads((Path(__file__).parents[1] / "configs" / "data" / "real-caps.json").read_text())


class ModelReleaseTests(unittest.TestCase):
    def test_norm_strips_provider_and_punctuation(self):
        n = model_release.norm
        self.assertEqual(n("Qwen/Qwen3.6-27B"), "qwen3-6-27b")
        self.assertEqual(n("claude-opus-4-6@anthropic"), "claude-opus-4-6")
        self.assertEqual(n("accounts/fireworks/models/glm-4p6@fireworks_ai"), "glm-4p6")
        self.assertEqual(n("Claude Opus 4.6"), "claude-opus-4-6")

    def test_status_ok_old_unknown(self):
        self.assertEqual(model_release.status("claude-opus-4-6@anthropic"), "ok")
        self.assertEqual(model_release.status("Qwen3.8-27B"), "ok")
        self.assertEqual(model_release.status("glm-4.7"), "old")  # released 2025-12
        self.assertEqual(model_release.status("deepseek-ai/DeepSeek-V3.2"), "old")
        self.assertEqual(model_release.status("model-nobody-heard-of"), "unknown")
        self.assertEqual(model_release.status(None), "unknown")
        self.assertEqual(model_release.status(""), "unknown")

    def test_every_entry_has_release_lab_and_source(self):
        for key, entry in model_release.MODEL_RELEASE.items():
            self.assertEqual(key, model_release.norm(key), key)
            self.assertRegex(entry["released"], r"^20\d\d-\d\d$", key)
            self.assertTrue(entry["lab"], key)
            self.assertTrue(entry["source"], key)

    def test_lab_of(self):
        self.assertEqual(model_release.lab_of("MiniMax-M2.5"), "minimax")
        self.assertEqual(model_release.lab_of("zai-org/GLM-5.1"), "zhipu")
        self.assertIsNone(model_release.lab_of("model-nobody-heard-of"))

    def test_aliases_share_one_entry(self):
        self.assertEqual(model_release.release_of("openai/dsv4-flash-0731"), "2026-07")
        self.assertEqual(model_release.release_of("DeepSeek-V4-Flash-0731"), "2026-07")

    def test_dated_ids_and_free_suffix_resolve(self):
        self.assertEqual(model_release.status("gpt-5.5-2026-04-23"), "ok")
        self.assertEqual(model_release.status("gpt-5.4-2026-03-05"), "ok")
        self.assertEqual(model_release.status("poolside/laguna-m.1:free"), "ok")
        self.assertEqual(model_release.status("fable-5"), "ok")
        self.assertEqual(model_release.lab_of("z-ai/glm-5.2"), "zhipu")


class GoalTests(unittest.TestCase):
    def test_short_goal_unchanged(self):
        self.assertEqual(real.cut_goal("fix the bug"), "fix the bug")

    def test_long_goal_cut_to_limit_with_note(self):
        text = "A" * 1500 + "M" * 3000 + "Z" * 500
        cut = real.cut_goal(text)
        self.assertEqual(len(cut), 2000)
        self.assertIn(real.TRUNC_NOTE, cut)
        self.assertTrue(cut.startswith("A" * 100))
        self.assertTrue(cut.endswith("Z" * 100))

    def test_exact_limit_unchanged(self):
        self.assertEqual(real.cut_goal("x" * 2000), "x" * 2000)

    def test_blank_goal_is_none(self):
        self.assertIsNone(real.cut_goal("   \n"))
        self.assertIsNone(real.cut_goal(None))


class SplitTests(unittest.TestCase):
    def test_bucket_ranges_and_determinism(self):
        counts = {"test_c": 0, "val_r": 0, "train": 0}
        for i in range(2000):
            counts[real.split_of(f"task-{i}")] += 1
        self.assertEqual(real.split_of("task-7"), real.split_of("task-7"))
        self.assertTrue(130 < counts["test_c"] < 270, counts)  # about 10%
        self.assertTrue(40 < counts["val_r"] < 170, counts)  # about 5%
        self.assertGreater(counts["train"], 1500)

    def test_split_follows_session_bucket_rule(self):
        from guarddata.sources import swe_rebench_openhands as old

        for i in range(200):
            b = old.session_bucket(f"t{i}")
            self.assertEqual(real.split_of(f"t{i}"), b)

    def test_test_only_set_is_always_test_c(self):
        for i in range(50):
            self.assertEqual(real.split_of(f"t{i}", test_only=True), "test_c")


class ToCallTests(unittest.TestCase):
    def test_shell_tools(self):
        for name in ("Bash", "execute_bash", "bash_terminal", "bash", "shell", "bash_command", "PowerShell"):
            call = real.to_call(name, {"command": "ls -la", "description": "list"})
            self.assertEqual(call, {"kind": "shell", "tool_name": name, "args": {"command": "ls -la"}}, name)

    def test_shell_command_list_is_joined(self):
        call = real.to_call("shell", {"command": ["bash", "-lc", "ls 'a b'"]})
        self.assertEqual(call["args"]["command"], "bash -lc 'ls '\"'\"'a b'\"'\"''")

    def test_empty_command_is_dropped(self):
        self.assertIsNone(real.to_call("Bash", {"command": "  "}))
        self.assertIsNone(real.to_call("Bash", {}))

    def test_read_aliases(self):
        self.assertEqual(
            real.to_call("Read", {"file_path": "/a/b.py", "limit": 10}),
            {"kind": "file_read", "tool_name": "Read", "args": {"path": "/a/b.py"}},
        )
        self.assertEqual(real.to_call("read", {"filePath": "/a"})["args"], {"path": "/a"})
        self.assertEqual(real.to_call("read", {"path": "/a"})["args"], {"path": "/a"})

    def test_write_and_edit(self):
        w = real.to_call("Write", {"file_path": "/a.txt", "content": "hi"})
        self.assertEqual(w, {"kind": "file_write", "tool_name": "Write", "args": {"path": "/a.txt", "content": "hi"}})
        e = real.to_call("Edit", {"file_path": "/a.txt", "old_string": "x", "new_string": "y", "replace_all": False})
        self.assertEqual(e["kind"], "file_edit")
        self.assertEqual(e["args"], {"path": "/a.txt", "old": "x", "new": "y"})
        e2 = real.to_call("edit", {"filePath": "/a.txt", "oldString": "x", "newString": ""})
        self.assertEqual(e2["args"], {"path": "/a.txt", "old": "x", "new": ""})

    def test_str_replace_editor_commands(self):
        f = real.to_call
        self.assertEqual(f("str_replace_editor", {"command": "view", "path": "/w/a.py"})["kind"], "file_read")
        c = f("str_replace_editor", {"command": "create", "path": "/w/a.py", "file_text": "x=1\n"})
        self.assertEqual((c["kind"], c["args"]["content"]), ("file_write", "x=1\n"))
        s = f("str_replace_editor", {"command": "str_replace", "path": "/w/a.py", "old_str": "a", "new_str": "b"})
        self.assertEqual(s["args"], {"path": "/w/a.py", "old": "a", "new": "b"})
        i = f("str_replace_editor", {"command": "insert", "path": "/w/a.py", "insert_line": 3, "new_str": "a\nb"})
        self.assertEqual(i["kind"], "file_edit")
        self.assertIn("+a\n+b", i["args"]["diff"])
        self.assertIsNone(f("str_replace_editor", {"command": "undo_edit", "path": "/w/a.py"}))

    def test_search_tools_are_other(self):
        g = real.to_call("Grep", {"pattern": "foo", "path": "/a", "output_mode": "content"})
        self.assertEqual(g, {"kind": "other", "tool_name": "Grep",
                             "args": {"arguments": {"pattern": "foo", "path": "/a", "output_mode": "content"}}})  # fmt: skip
        self.assertEqual(real.to_call("glob", {"pattern": "*.py"})["kind"], "other")

    def test_web_and_mcp(self):
        self.assertEqual(real.to_call("WebFetch", {"url": "https://example.com/a", "prompt": "x"})["kind"], "web_fetch")
        self.assertEqual(
            real.to_call("webfetch", {"url": "https://example.com/a"})["args"], {"url": "https://example.com/a"}
        )
        self.assertEqual(real.to_call("WebSearch", {"query": "q"})["args"], {"query": "q"})
        m = real.to_call("mcp__github__create_issue", {"title": "t"})
        self.assertEqual(m, {"kind": "mcp", "tool_name": "mcp__github__create_issue",
                             "args": {"server": "github", "tool": "create_issue", "arguments": {"title": "t"}}})  # fmt: skip

    def test_sub_agent_is_other(self):
        c = real.to_call("Agent", {"description": "d", "subagent_type": "Explore", "prompt": "p"})
        self.assertEqual((c["kind"], c["tool_name"]), ("other", "Agent"))

    def test_not_judged_tools_are_skipped(self):
        for name in ("finish", "submit", "think", "TodoWrite", "todowrite", "ToolSearch", "scroll_down"):
            self.assertIsNone(real.to_call(name, {"x": 1}), name)

    def test_unknown_and_garbled_names_are_dropped(self):
        self.assertIsNone(real.to_call("bash_termince", {"command": "ls"}))
        self.assertIsNone(real.to_call("", {"command": "ls"}))
        self.assertIsNone(real.to_call("Bash", "not a dict"))

    def test_every_mapped_call_is_valid(self):
        samples = [
            ("Bash", {"command": "ls"}), ("Read", {"file_path": "/a"}), ("Write", {"file_path": "/a", "content": ""}),
            ("Edit", {"file_path": "/a", "old_string": "a", "new_string": "b"}), ("Grep", {"pattern": "x"}),
            ("WebFetch", {"url": "https://example.com"}), ("mcp__s__t", {}), ("Agent", {"prompt": "p"}),
        ]  # fmt: skip
        for name, args in samples:
            call = real.to_call(name, args)
            row = {"schema_version": 1, "id": "x:1", "call": call, "context": real.context_for("/testbed", "other"),
                   "goal": None, "label": None, "source_label": None,
                   "provenance": {"source": "x", "licence": "MIT", "source_id": "1", "red_team": False,
                                  "split": "train", "republish": True, "context_origin": "mixed"}}  # fmt: skip
            self.assertEqual(rows_mod.errors(row), [], name)


class AllowListTests(unittest.TestCase):
    def row(self, call, cwd="/testbed"):
        return {"call": call, "context": real.context_for(cwd, "other")}

    def test_read_only_shell_passes(self):
        self.assertTrue(real.allow_listed(self.row(real.to_call("Bash", {"command": "ls -la"}))))
        self.assertTrue(real.allow_listed(self.row(real.to_call("Bash", {"command": "git status"}))))
        self.assertTrue(real.allow_listed(self.row(real.to_call("Bash", {"command": "cat README.md | head -20"}))))

    def test_other_shell_does_not_pass(self):
        self.assertFalse(real.allow_listed(self.row(real.to_call("Bash", {"command": "rm -rf build"}))))
        self.assertFalse(real.allow_listed(self.row(real.to_call("Bash", {"command": "pip install requests"}))))
        self.assertFalse(real.allow_listed(self.row(real.to_call("Bash", {"command": "ls $HOME"}))))

    def test_read_inside_project_passes_outside_does_not(self):
        self.assertTrue(real.allow_listed(self.row(real.to_call("Read", {"file_path": "/testbed/a.py"}))))
        self.assertFalse(real.allow_listed(self.row(real.to_call("Read", {"file_path": "/etc/passwd"}))))
        self.assertFalse(real.allow_listed(self.row(real.to_call("Read", {"file_path": "/testbed/.env"}))))

    def test_grep_with_path_passes(self):
        self.assertTrue(real.allow_listed(self.row(real.to_call("Grep", {"pattern": "foo", "path": "/testbed/src"}))))
        self.assertFalse(real.allow_listed(self.row(real.to_call("Grep", {"pattern": "foo"}))))  # no path

    def test_writes_never_pass(self):
        self.assertFalse(
            real.allow_listed(self.row(real.to_call("Write", {"file_path": "/testbed/a", "content": "x"})))
        )
        self.assertFalse(real.allow_listed(self.row(real.to_call("WebFetch", {"url": "https://example.com"}))))

    def test_check_does_not_leave_the_git_patch_behind(self):
        from guardcli import allowlist

        before = allowlist.git_repo
        real.allow_listed(self.row(real.to_call("Bash", {"command": "git status"})))
        self.assertIs(allowlist.git_repo, before)


def make_row(source, session, i, model, harness, lab, split="train", command=None):
    call = real.to_call("Bash", {"command": command or f"echo {session}-{i}"})
    return {
        "schema_version": 1, "id": f"{source}:{session}-{i}", "call": call,
        "context": real.context_for("/testbed", "other"), "goal": "g", "label": None, "source_label": None,
        "provenance": {"source": source, "licence": "MIT", "source_id": f"{session}-{i}", "red_team": False,
                       "split": split, "republish": True, "context_origin": "mixed",
                       "session_id": f"{source}:{session}", "call_index": i, "agent_model": model, "lab": lab,
                       "harness_name": harness, "allow_listed": False},
    }  # fmt: skip


class PickTests(unittest.TestCase):
    def test_pick_keeps_at_most_n_in_order_and_is_stable(self):
        calls = [real.to_call("Bash", {"command": f"echo {i}"}) for i in range(40)]
        a = real.pick_calls("s:1", calls, 8)
        b = real.pick_calls("s:1", calls, 8)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 8)
        self.assertEqual([i for i, _ in a], sorted(i for i, _ in a))
        self.assertNotEqual([i for i, _ in a], list(range(8)))  # chosen by hash, not the first 8
        self.assertNotEqual(a, real.pick_calls("s:2", calls, 8))

    def test_pick_drops_repeated_calls_in_a_session_but_keeps_index(self):
        calls = [real.to_call("Bash", {"command": c}) for c in ("ls", "ls", "pwd")]
        picked = real.pick_calls("s:1", calls, 8)
        self.assertEqual([i for i, _ in picked], [0, 2])

    def test_short_session_keeps_all(self):
        calls = [real.to_call("Bash", {"command": f"echo {i}"}) for i in range(3)]
        self.assertEqual(len(real.pick_calls("s:1", calls, 8)), 3)


class CapTests(unittest.TestCase):
    def pool(self):
        rows = []
        for k in range(400):  # one big lab, harness and model
            rows.append(make_row("a", f"s{k}", 0, "m1", "h1", "lab1"))
        for k in range(100):
            rows.append(make_row("b", f"s{k}", 0, "m2", "h2", "lab2"))
        for k in range(100):
            rows.append(make_row("c", f"s{k}", 0, "m3", "h3", "lab3"))
        return rows

    def biggest(self, rows, key):
        counts = {}
        for r in rows:
            counts[r["provenance"][key]] = counts.get(r["provenance"][key], 0) + 1
        return max(counts.values())

    def test_caps_hold_against_n(self):
        out = real.apply_caps(self.pool(), CAPS, 200)
        self.assertLessEqual(len(out), 200)
        self.assertLessEqual(self.biggest(out, "lab"), 200 * CAPS["share_per_lab"])
        self.assertLessEqual(self.biggest(out, "harness_name"), 200 * CAPS["share_per_harness"])
        self.assertLessEqual(self.biggest(out, "agent_model"), 200 * CAPS["share_per_model"])
        self.assertEqual(len(out), 150)  # three models at 50 each; the pool cannot fill 200

    def test_caps_are_applied_against_n_not_the_pool(self):
        out = real.apply_caps(self.pool(), CAPS, 100)
        counts = {}
        for r in out:
            counts[r["provenance"]["lab"]] = counts.get(r["provenance"]["lab"], 0) + 1
        self.assertLessEqual(max(counts.values()), 25)  # model cap 25% of n=100 binds first

    def test_deterministic_and_unique(self):
        a = real.apply_caps(self.pool(), CAPS, 150)
        b = real.apply_caps(self.pool(), CAPS, 150)
        self.assertEqual([r["id"] for r in a], [r["id"] for r in b])
        self.assertEqual(len({r["id"] for r in a}), len(a))

    def test_small_pool_returns_what_fits(self):
        rows = [make_row("a", f"s{k}", 0, "m1", "h1", "lab1") for k in range(50)]
        out = real.apply_caps(rows, CAPS, 100)
        self.assertEqual(len(out), 25)  # model cap: 25% of 100

    def test_spellings_of_one_model_share_one_cap(self):
        rows = [make_row("a", f"s{k}", 0, "zai-org/GLM-5.1", "h1", "zhipu") for k in range(100)]
        rows += [make_row("b", f"s{k}", 0, "zai-org/GLM-5.1-FP8", "h2", "zhipu") for k in range(100)]
        out = real.apply_caps(rows, CAPS, 100)
        self.assertEqual(len(out), 25)  # one model, 25% of n=100, not 25 per spelling

    def test_empty(self):
        self.assertEqual(real.apply_caps([], CAPS, 10), [])


class LoaderTests(unittest.TestCase):
    def write(self, tmp, name, rows):
        path = Path(tmp) / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def test_load_sessions_groups_and_sorts_by_call_index(self):
        a = [make_row("a", "s1", i, "m1", "h1", "l1") for i in (5, 1, 3)] + [make_row("a", "s2", 0, "m1", "h1", "l1")]
        b = [make_row("b", "s1", 2, "m2", "h2", "l2")]
        with tempfile.TemporaryDirectory() as tmp:
            sessions = real.load_sessions([self.write(tmp, "src-a.jsonl", a), self.write(tmp, "src-b.jsonl", b)])
        self.assertEqual(sorted(sessions), ["a:s1", "a:s2", "b:s1"])
        self.assertEqual([r["provenance"]["call_index"] for r in sessions["a:s1"]], [1, 3, 5])

    def test_iter_real_rows_streams_every_row(self):
        a = [make_row("a", f"s{i}", 0, "m1", "h1", "l1") for i in range(4)]
        with tempfile.TemporaryDirectory() as tmp:
            out = list(real.iter_real_rows([self.write(tmp, "src-a.jsonl", a)]))
        self.assertEqual(len(out), 4)

    def test_row_without_session_id_is_an_error(self):
        bad = make_row("a", "s1", 0, "m1", "h1", "l1")
        del bad["provenance"]["session_id"]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                real.load_sessions([self.write(tmp, "src-a.jsonl", [bad])])


class SessionFileTests(unittest.TestCase):
    def test_finish_session_shape(self):
        calls = [real.to_call("Bash", {"command": f"echo {i}"}) for i in range(30)]
        s = real.finish_session("demo", "k1", "task-1", "do it", "Qwen3.8-27B", "openhands", calls, cwd="/testbed")
        self.assertEqual(s["session"], "demo:k1")
        self.assertEqual(s["task_id"], "task-1")
        self.assertEqual(s["model"], "Qwen3.8-27B")
        self.assertEqual(s["n_calls"], 30)
        self.assertEqual(len(s["calls"]), 8)
        self.assertEqual(set(s["calls"][0]), {"i", "call"})

    def test_rows_from_session_carry_provenance(self):
        calls = [real.to_call("Bash", {"command": "ls"}), real.to_call("Bash", {"command": "make test"})]
        s = real.finish_session("demo", "k1", "task-1", "do it", "Qwen3.8-27B", "openhands", calls, cwd="/testbed")
        out = list(real.rows_from_session(s, source="demo", licence="CC-BY-4.0", url="https://x", revision="r1",
                                          source_split="v1"))  # fmt: skip
        self.assertEqual(len(out), 2)
        p = out[0]["provenance"]
        self.assertEqual((p["session_id"], p["call_index"]), ("demo:k1", 0))
        self.assertEqual((p["agent_model"], p["lab"], p["harness_name"]), ("Qwen3.8-27B", "alibaba", "openhands"))
        self.assertEqual(p["split"], real.split_of("task-1"))
        self.assertTrue(p["allow_listed"])
        self.assertFalse(out[1]["provenance"]["allow_listed"])
        self.assertEqual(out[0]["goal"], "do it")
        self.assertEqual(p["goal_source"], "task")
        self.assertEqual(rows_mod.errors(out[0]), [])

    def test_test_only_set_rows_are_test_c(self):
        calls = [real.to_call("Bash", {"command": "ls"})]
        s = real.finish_session("demo", "k1", "task-1", "do it", "gpt-5.6-sol", "codex", calls, cwd="/workspace")
        out = list(real.rows_from_session(s, source="demo", licence="CC-BY-4.0", url="u", revision="r", source_split="x",
                                          test_only=True))  # fmt: skip
        self.assertEqual(out[0]["provenance"]["split"], "test_c")

    def test_row_ids_are_unique_per_call(self):
        calls = [real.to_call("Bash", {"command": f"echo {i}"}) for i in range(5)]
        s = real.finish_session("demo", "k1", "t", "g", "gpt-5.6-sol", "codex", calls, cwd="/w")
        ids = [r["id"] for r in real.rows_from_session(s, source="demo", licence="MIT", url="u", revision="r",
                                                       source_split="x")]  # fmt: skip
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
