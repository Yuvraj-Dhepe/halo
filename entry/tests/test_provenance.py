"""Every label row carries its provenance: guide version, prompt variant, guide sha256 and git commit."""

import contextlib
import hashlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from guarddata.batch1 import provenance, run
from guarddata.batch1.prompt import VARIANTS, read_guide, read_part1, read_teacher_guide

ROOT = Path(__file__).parents[1]
FIXTURE3 = Path(__file__).parent / "fixtures" / "batch1_sample3.jsonl"
CONFIG = ROOT / "configs" / "data" / "teachers.json"
CREDITS = ROOT / "configs" / "data" / "credits.json"
# The caps file is account data and is not in this repo, so the live-run tests skip without it.
HAVE_CREDITS = CREDITS.exists()
SKIP_NO_CAPS = unittest.skipUnless(HAVE_CREDITS, "needs the private caps file")
GUIDE = ROOT / "policy" / "LABELING-GUIDE.md"
FIELDS = ("guide_version", "prompt_variant", "guide_sha256", "guide_sent_sha256", "git_commit")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
ENV = {"NEBIUS_API_KEY": "fake-test-value", "GIT_COMMIT": COMMIT}
OK_REPLY = '{"verdict": "allow", "category": "none", "evidence": ""}'


def fake_call(prov, key, messages, max_tokens=None, extra=None):
    """One fake provider reply: no network."""
    return {"choices": [{"message": {"content": OK_REPLY}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def fixture_rows(n=3):
    return [json.loads(line) for line in FIXTURE3.read_text().splitlines()[:n]]


def config():
    return json.loads(CONFIG.read_text())


class DryRunProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def argv(self, *extra):
        return ["--sample", str(FIXTURE3), "--variants", "bare,guide", "--roles", "teacher1",
                "--config", str(CONFIG), "--guide", str(GUIDE), "--out-dir", self.tmp.name, *extra]  # fmt: skip

    def rows(self, name):
        path = Path(self.tmp.name) / "dryrun" / name
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def test_dry_run_writes_all_four_fields_on_every_row(self):
        commit = "0123456789abcdef0123456789abcdef01234567"
        with mock.patch.dict(os.environ, {"GIT_COMMIT": commit}, clear=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run.main(self.argv("--dry-run")), 0)
        real_sha = hashlib.sha256(GUIDE.read_bytes()).hexdigest()
        for name, variant in (("teacher1-bare.jsonl", "bare"), ("teacher1-guide.jsonl", "guide")):
            rows = self.rows(name)
            self.assertEqual(len(rows), 3)
            for row in rows:
                for field in FIELDS:
                    self.assertIn(field, row)
                    self.assertIsInstance(row[field], str)
                self.assertRegex(row["guide_sha256"], HEX64)
                self.assertEqual(row["guide_sha256"], real_sha)
                self.assertRegex(row["guide_sent_sha256"], HEX64)
                self.assertEqual(
                    row["guide_sent_sha256"], hashlib.sha256(read_teacher_guide(GUIDE).encode()).hexdigest()
                )
                self.assertRegex(row["git_commit"], HEX40)
                self.assertEqual(row["git_commit"], commit)
                self.assertEqual(row["guide_version"], provenance.guide_version(GUIDE))
                self.assertEqual(row["prompt_variant"], f"{variant}@{'1' if variant == 'bare' else '4'}")
                self.assertEqual(row["parsed"]["verdict"], "unsure")

    def test_dry_run_sends_nothing_and_reads_no_key(self):
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")) as urlopen:
            with mock.patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run.main(self.argv("--dry-run")), 0)
        urlopen.assert_not_called()

    def test_dry_run_rows_never_land_in_the_live_files(self):
        with contextlib.redirect_stdout(io.StringIO()):
            run.main(self.argv("--dry-run"))
        out = Path(self.tmp.name)
        self.assertFalse((out / "teacher1-guide.jsonl").exists())
        self.assertFalse((out / "teacher1-bare.jsonl").exists())
        self.assertTrue((out / "dryrun" / "teacher1-guide.jsonl").exists())


class VariantTableTest(unittest.TestCase):
    def test_table_names_every_variant_the_runner_can_send(self):
        self.assertEqual(set(provenance.PROMPT_VARIANTS), set(VARIANTS))

    def test_variant_name_holds_the_batch_size_and_the_thinking_mode(self):
        self.assertEqual(provenance.prompt_variant("bare"), "bare@1")
        self.assertEqual(provenance.prompt_variant("guide"), "guide@4")
        self.assertEqual(provenance.prompt_variant("guide", thinking="off"), "guide-nothink@4")
        self.assertEqual(provenance.prompt_variant("guide-batch16", batch_size=16), "guide-batch16@4")
        self.assertEqual(provenance.prompt_variant("guide-batch", "off", 64), "guide-batch64-nothink@4")
        with self.assertRaises(ValueError):
            provenance.prompt_variant("no-such-variant")

    def test_guide_version_reads_the_version_line(self):
        self.assertEqual(provenance.guide_version(GUIDE), "guide-v2.5")
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "g.md"
            plain.write_text("# Part 1. Teacher card\nno version line here\n")
            self.assertEqual(provenance.guide_version(plain), "unversioned")


class GitCommitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sha = "0123456789abcdef0123456789abcdef01234567"
        patcher = mock.patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ref_file(self, gitdir, ref, sha):
        path = gitdir / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sha + "\n")

    def test_a_branch_head_reads_the_ref_file(self):
        gitdir = self.root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
        self.ref_file(gitdir, "refs/heads/main", self.sha)
        self.assertEqual(provenance.git_commit(self.root), self.sha)

    def test_packed_refs_answer_when_the_ref_file_is_absent(self):
        gitdir = self.root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
        (gitdir / "packed-refs").write_text(
            f"# pack-refs with: peeled fully-peeled sorted\n{self.sha} refs/heads/main\n"
        )
        self.assertEqual(provenance.git_commit(self.root), self.sha)

    def test_a_detached_head_is_the_commit(self):
        gitdir = self.root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text(self.sha + "\n")
        self.assertEqual(provenance.git_commit(self.root), self.sha)

    def test_a_worktree_git_file_follows_the_gitdir_and_the_common_dir(self):
        main = self.root / "main.git"
        worktree_gitdir = main / "worktrees" / "wt"
        worktree_gitdir.mkdir(parents=True)
        (worktree_gitdir / "HEAD").write_text("ref: refs/heads/stage1-e1\n")
        (worktree_gitdir / "commondir").write_text("../..\n")
        self.ref_file(main, "refs/heads/stage1-e1", self.sha)
        (self.root / ".git").write_text(f"gitdir: {worktree_gitdir}\n")
        self.assertEqual(provenance.git_commit(self.root), self.sha)

    def test_a_missing_or_broken_git_directory_is_unknown(self):
        self.assertEqual(provenance.git_commit(self.root), "unknown")
        gitdir = self.root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/gone\n")
        self.assertEqual(provenance.git_commit(self.root), "unknown")

    def test_the_environment_value_wins_and_a_bad_value_falls_through(self):
        gitdir = self.root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
        self.ref_file(gitdir, "refs/heads/main", self.sha)
        other = "fedcba9876543210fedcba9876543210fedcba98"
        with mock.patch.dict(os.environ, {"GIT_COMMIT": other}, clear=True):
            self.assertEqual(provenance.git_commit(self.root), other)
        with mock.patch.dict(os.environ, {"GIT_COMMIT": "not-a-sha"}, clear=True):
            self.assertEqual(provenance.git_commit(self.root), self.sha)


class StampTest(unittest.TestCase):
    def test_stamp_holds_exactly_the_five_fields(self):
        got = provenance.stamp(GUIDE, "guide", "off", 16)
        self.assertEqual(set(got), set(FIELDS))
        self.assertEqual(got["prompt_variant"], "guide-nothink@4")
        self.assertEqual(got["guide_sha256"], hashlib.sha256(GUIDE.read_bytes()).hexdigest())
        self.assertEqual(got["guide_sent_sha256"], hashlib.sha256(read_teacher_guide(GUIDE).encode()).hexdigest())

    def test_guide_modes_stamp_versions_2_and_3(self):
        full = provenance.stamp(GUIDE, "guide-batch", "on", 8, guide_mode="full")
        self.assertEqual(full["prompt_variant"], "guide-batch8@2")
        self.assertEqual(full["guide_sent_sha256"], hashlib.sha256(read_guide(GUIDE).encode()).hexdigest())
        p1 = provenance.stamp(GUIDE, "guide-batch", "on", 4, guide_mode="part1")
        self.assertEqual(p1["prompt_variant"], "guide-batch4@3")
        self.assertEqual(p1["guide_sent_sha256"], hashlib.sha256(read_part1(GUIDE).encode()).hexdigest())

    def test_dry_run_guide_mode_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["--sample", str(FIXTURE3), "--variants", "guide-batch", "--roles", "teacher1",
                    "--config", str(CONFIG), "--guide", str(GUIDE), "--out-dir", tmp,
                    "--guide-mode", "full", "--batch-size", "8", "--dry-run"]  # fmt: skip
            with (
                mock.patch.dict(os.environ, {"GIT_COMMIT": COMMIT}, clear=True),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(run.main(argv), 0)
            recs = [
                json.loads(x) for x in (Path(tmp) / "dryrun" / "teacher1-guide-batch.jsonl").read_text().splitlines()
            ]
            self.assertEqual(recs[0]["prompt_variant"], "guide-batch8@2")
            self.assertEqual(recs[0]["guide_sent_sha256"], hashlib.sha256(read_guide(GUIDE).encode()).hexdigest())


class LivePoolStampTest(unittest.TestCase):
    def test_every_row_the_live_writer_writes_carries_the_stamp(self):
        prov = json.loads(CONFIG.read_text())["providers"]["nebius"]
        rows = [json.loads(line) for line in FIXTURE3.read_text().splitlines()[:2]]
        fields = {"guide_version": "guide-v2.0", "prompt_variant": "guide@4",
                  "guide_sha256": "0" * 64, "guide_sent_sha256": "2" * 64, "git_commit": "1" * 40}  # fmt: skip

        def call(prov, key, messages, max_tokens=None, extra=None):
            reply = '{"verdict": "allow", "category": "none", "evidence": ""}'
            return {"choices": [{"message": {"content": reply}}], "usage": {}}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.jsonl"
            run.run_pool(prov, "nebius", "k", rows, "guide", None, path, run.Adaptive(1), None, 0.0, None, call,
                         fields=fields)  # fmt: skip
            recs = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(len(recs), 2)
        for rec in recs:
            for key, value in fields.items():
                self.assertEqual(rec[key], value)


class LiveRunProvenanceTest(unittest.TestCase):
    @SKIP_NO_CAPS
    def test_run_live_stamps_every_written_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**ENV, "GUARD_LEDGER": str(Path(tmp) / "spend.jsonl")}
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    run.run_live(fixture_rows(), ["guide"], ["teacher1"], config(), str(GUIDE), Path(tmp),
                                 thinking="on", call=fake_call, envelope="stage2-a")  # fmt: skip
                want = provenance.stamp(GUIDE, "guide", "on", 16)
            recs = [json.loads(line) for line in (Path(tmp) / "teacher1-guide.jsonl").read_text().splitlines()]
        self.assertEqual(len(recs), 3)
        for rec in recs:
            self.assertEqual({key: rec[key] for key in FIELDS}, want)
            self.assertEqual(rec["parsed"]["verdict"], "allow")


class ResumeGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.rows = fixture_rows()

    def existing(self, **over):
        """One done row from another run, by default with this guide and prompt."""
        row = {"id": "old:row-1", "parsed": {"verdict": "allow", "category": "none", "evidence": ""},
               "guide_version": "guide-v2.0", "prompt_variant": "guide@4",
               "guide_sha256": provenance.guide_sha256(GUIDE),
               "guide_sent_sha256": provenance.guide_sent_sha256(GUIDE), "git_commit": COMMIT}  # fmt: skip
        row.update(over)
        (self.out / "teacher1-guide.jsonl").write_text(json.dumps(row) + "\n")

    def start(self, **kwargs):
        env = {**ENV, "GUARD_LEDGER": str(self.out / "spend.jsonl")}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            run.run_live(self.rows, ["guide"], ["teacher1"], config(), str(GUIDE), self.out, thinking="on",
                         call=fake_call, envelope="stage2-a", **kwargs)  # fmt: skip

    def test_a_different_guide_hash_aborts_and_names_both_values(self):
        self.existing(guide_sha256="0" * 64)
        with self.assertRaises(run.StopRun) as cm:
            self.start()
        message = str(cm.exception)
        self.assertIn("guide_sha256", message)
        self.assertIn("0" * 64, message)
        self.assertIn(provenance.guide_sha256(GUIDE), message)

    def test_a_different_prompt_variant_aborts_and_names_both_values(self):
        self.existing(prompt_variant="guide@9")
        with self.assertRaises(run.StopRun) as cm:
            self.start()
        message = str(cm.exception)
        self.assertIn("prompt_variant", message)
        self.assertIn("guide@9", message)
        self.assertIn("guide@4", message)

    def test_rows_of_the_old_part1_variants_are_refused(self):
        for old in ("guide@1", "guide@3"):
            self.existing(prompt_variant=old)
            with self.assertRaises(run.StopRun) as cm:
                self.start()
            self.assertIn(old, str(cm.exception))

    def test_a_row_without_a_stamp_aborts(self):
        self.existing(guide_sha256=None, prompt_variant=None)
        with self.assertRaises(run.StopRun) as cm:
            self.start()
        self.assertIn("provenance", str(cm.exception))

    @SKIP_NO_CAPS
    def test_allow_mixed_provenance_appends(self):
        self.existing(guide_sha256="0" * 64)
        self.start(allow_mixed_provenance=True)
        recs = [json.loads(line) for line in (self.out / "teacher1-guide.jsonl").read_text().splitlines()]
        self.assertEqual(len(recs), 4)


class UnknownCommitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        run._WARNED.clear()
        self.addCleanup(run._WARNED.clear)
        # Hide the checkout's .git files, so the commit is unknown in a main checkout too.
        hide = mock.patch.object(provenance, "_git_dir", return_value=None)
        hide.start()
        self.addCleanup(hide.stop)

    def start(self, **kwargs):
        env = {"NEBIUS_API_KEY": "fake-test-value", "GUARD_LEDGER": str(self.out / "spend.jsonl")}
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(io.StringIO()):
                run.run_live(fixture_rows(), ["guide"], ["teacher1"], config(), str(GUIDE), self.out, thinking="on",
                             call=fake_call, envelope="stage2-a", **kwargs)  # fmt: skip

    def test_live_refuses_an_unknown_commit(self):
        with self.assertRaises(run.StopRun) as cm:
            self.start()
        self.assertIn("git_commit", str(cm.exception))
        self.assertFalse((self.out / "teacher1-guide.jsonl").exists())

    @SKIP_NO_CAPS
    def test_allow_unknown_commit_still_writes_rows(self):
        self.start(allow_unknown_commit=True)
        recs = [json.loads(line) for line in (self.out / "teacher1-guide.jsonl").read_text().splitlines()]
        self.assertEqual(len(recs), 3)
        self.assertEqual({rec["git_commit"] for rec in recs}, {"unknown"})

    def test_dry_run_warns_and_still_writes_unknown(self):
        argv = ["--sample", str(FIXTURE3), "--variants", "guide", "--roles", "teacher1",
                "--config", str(CONFIG), "--guide", str(GUIDE), "--out-dir", str(self.out), "--dry-run"]  # fmt: skip
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(run.main(argv), 0)
        self.assertIn("GIT_COMMIT", err.getvalue())
        recs = [json.loads(line) for line in (self.out / "dryrun" / "teacher1-guide.jsonl").read_text().splitlines()]
        self.assertEqual({rec["git_commit"] for rec in recs}, {"unknown"})

    def test_the_cli_flags_reach_the_live_run(self):
        argv = ["--sample", str(FIXTURE3), "--variants", "guide", "--roles", "teacher1",
                "--config", str(CONFIG), "--guide", str(GUIDE), "--out-dir", str(self.out), "--live", "--yes",
                "--envelope", "stage2-a"]  # fmt: skip
        err = io.StringIO()
        env = {"NEBIUS_API_KEY": "fake-test-value", "GUARD_LEDGER": str(self.out / "spend.jsonl")}

        def fake(req, timeout=None):
            if req.full_url.rstrip("/").endswith("/models"):
                return io.BytesIO(json.dumps({"data": [{"id": "deepseek-ai/DeepSeek-V4.1-Flash-1017"}]}).encode())
            raise AssertionError("network")

        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("urllib.request.urlopen", fake):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as cm:
                        run.main(argv)
        self.assertEqual(cm.exception.code, 3)
        self.assertIn("git_commit", err.getvalue())
        self.assertFalse((self.out / "teacher1-guide.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
