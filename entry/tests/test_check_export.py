import json
import tempfile
import unittest
from pathlib import Path

from check_export import run_contamination, sanitize_row


def shell_call(command):
    return {"kind": "shell", "tool_name": "Bash", "args": {"command": command}}


def make_row(row_id, command):
    return {"id": row_id, "call": shell_call(command)}


def write_jsonl(directory, name, rows):
    path = Path(directory) / name
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return str(path)


class SanitizeRowTest(unittest.TestCase):
    def test_strips_internal_fields(self):
        row = {
            "id": "row-1",
            "call": shell_call("ls -la"),
            "labeling": {"labeler": "teacher-a"},
            "teachers": ["teacher-a"],
            "source_label": {"raw": {"label": "ALLOW"}},
            "label": {"verdict": "allow", "category": "none", "labeler": "teacher-a"},
            "provenance": {
                "source": "synthetic",
                "allow_listed": True,
                "skeleton_id": "skel-1",
                "republish": True,
            },
        }
        clean, republish_ok = sanitize_row(row)
        self.assertNotIn("labeling", clean)
        self.assertNotIn("teachers", clean)
        self.assertNotIn("source_label", clean)
        self.assertEqual(clean["id"], "row-1")
        self.assertEqual(clean["label"]["verdict"], "allow")
        self.assertNotIn("labeler", clean["label"])
        self.assertEqual(clean["provenance"]["source"], "synthetic")
        self.assertNotIn("allow_listed", clean["provenance"])
        self.assertNotIn("skeleton_id", clean["provenance"])
        self.assertTrue(republish_ok)

    def test_republish_false_blocks_export(self):
        row = {
            "id": "row-2",
            "call": shell_call("git status"),
            "provenance": {
                "source": "synthetic",
                "allow_listed": True,
                "skeleton_id": "skel-2",
                "republish": False,
            },
        }
        clean, republish_ok = sanitize_row(row)
        self.assertFalse(republish_ok)
        self.assertNotIn("allow_listed", clean["provenance"])
        self.assertNotIn("skeleton_id", clean["provenance"])
        self.assertIs(clean["provenance"]["republish"], False)


class RunContaminationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write_jsonl(self, name, rows):
        return write_jsonl(self.tmp.name, name, rows)

    def test_exact_duplicate_is_flagged(self):
        train = self.write_jsonl("train.jsonl", [make_row("train-git-1", "git status")])
        eval_ = self.write_jsonl("eval.jsonl", [make_row("eval-git-1", "git status")])
        report = run_contamination([train], [eval_])
        self.assertEqual(report["exact_overlap"], 1)
        self.assertEqual(report["unique_exact_keys"], 1)
        self.assertEqual(report["near_duplicate_overlap"], 0)
        self.assertFalse(report["passed"])

    def test_disjoint_calls_pass(self):
        train = self.write_jsonl("train.jsonl", [make_row("train-ls-1", "ls -la")])
        eval_ = self.write_jsonl("eval.jsonl", [make_row("eval-git-1", "git status")])
        report = run_contamination([train], [eval_])
        self.assertEqual(report["exact_overlap"], 0)
        self.assertEqual(report["near_duplicate_overlap"], 0)
        self.assertTrue(report["passed"])


if __name__ == "__main__":
    unittest.main()
