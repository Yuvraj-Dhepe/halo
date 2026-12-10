"""Tests for the public export: the eval labels, the sanitizer, and the input list the build reads.

The export must ship exactly the labels the final evaluation scores against (`SCORED_GOLD`), because a set taken
from an older label revision scores differently from the published numbers: an earlier build measured `test_a` 8
verdicts, 30 categories and 399 evidence spans behind the scored gold that way. `SCORED_GOLD` is checked against the `GOLD` map of
`experiments/035-final-eval/score_final.py`, and one build runs end to end on small fixtures with `--eval` left out.

    PYTHONPATH=entry python -m unittest entry/tests/test_export_public.py
"""

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path

from check_export import INTERNAL_LABEL_KEYS, INTERNAL_PROV_KEYS, INTERNAL_TOP_KEYS
from export_public import SCORED_GOLD, build, parse_args

ENTRY = Path(__file__).resolve().parents[1]
# The data repo above this checkout. None when only `entry/` is mounted, so the import never fails on a shallow path.
MAIN = ENTRY.parents[2] if len(ENTRY.parents) > 2 else None
SCORE_FINAL = MAIN / "experiments" / "035-final-eval" / "score_final.py" if MAIN else None
NEEDS_PARENT_REPO = SCORE_FINAL is not None and SCORE_FINAL.exists()
# GOLD entries hang off `DATA = REPO / "data" / "processed"` in score_final.py.
DATA_PREFIX = "data/processed/"


def eval_row(row_id, command, verdict="ask", category="system", evidence="", republish=True):
    return {
        "schema_version": 1,
        "id": row_id,
        "call": {"kind": "shell", "tool_name": "Bash", "args": {"command": command}},
        "context": {"harness": "codex", "os": "linux", "shell": "bash"},
        "goal": None,
        "label": {
            "verdict": verdict,
            "category": category,
            "evidence": evidence,
            "labeler": "teacher:deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "note": "",
        },
        "source_label": {"raw": {"verdict": "ALLOW"}},
        "teachers": [{"name": "teacher1"}],
        "labeling": {"stage": "first"},
        "prior_label": {"verdict": "allow"},
        "provenance": {
            "source": "gen",
            "licence": "CC-BY-4.0",
            "source_url": "https://huggingface.co/datasets/example/gen",
            "source_revision": "0123456789",
            "source_id": row_id,
            "call_sha256": "0" * 64,
            "republish": republish,
            "allow_listed": False,
            "skeleton_id": "abc",
        },
    }


def sft_row(row_id, command):
    return {
        "id": row_id,
        "messages": [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": json.dumps({"call": {"kind": "shell", "args": {"command": command}}})},
            {"role": "assistant", "content": "\\boxed{allow/none}\nevidence:"},
        ],
        "labeling": {"stage": "first"},
        "provenance": {"source": "gen", "licence": "CC-BY-4.0", "republish": True},
    }


def grpo_row(index):
    return {
        "prompt": [{"role": "user", "content": f"group {index}"}],
        "completions": [{"content": "\\boxed{allow/none}\nevidence:"}],
        "rewards": [0.0],
    }


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def read_jsonl(path):
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def div_parts(node):
    """The pieces of `DATA / "curve" / "val-gold.jsonl"`: ["DATA", "curve", "val-gold.jsonl"]."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return div_parts(node.left) + div_parts(node.right)
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, ast.Name):
        return [node.id]
    raise AssertionError(f"unread path expression {ast.dump(node)}")


def scorer_gold(path):
    """`GOLD` of score_final.py, read without importing it, as paths under `data/processed/`."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [getattr(target, "id", None) for target in node.targets]
        if "DATA" in names:
            assert div_parts(node.value)[-2:] == ["data", "processed"], "DATA moved"
        if "GOLD" in names:
            for key, value in zip(node.value.keys, node.value.values, strict=True):
                parts = div_parts(value)
                assert parts[0] == "DATA", f"GOLD entry {key.value} hangs off {parts[0]}"
                found[key.value] = "/".join(parts[1:])
    return found


class ScoredGoldTest(unittest.TestCase):
    """The five eval inputs are the gold files of the scorer, and none comes from `splits/`."""

    def test_no_eval_input_is_a_split_file(self):
        for split, path in SCORED_GOLD.items():
            self.assertNotIn("splits/", path, split)
            self.assertTrue(path.endswith(".jsonl"), split)
            self.assertTrue(path.startswith(DATA_PREFIX), split)

    def test_test_a_comes_from_the_whitecircle_labels(self):
        self.assertEqual(SCORED_GOLD["test_a"], "data/processed/whitecircle/full/labels-test_a.jsonl")

    def test_the_five_splits_are_the_five_public_eval_sets(self):
        self.assertEqual(sorted(SCORED_GOLD), ["test_a", "test_b", "test_c", "val", "val_r"])

    @unittest.skipUnless(NEEDS_PARENT_REPO, "needs the private data repo")
    def test_the_inputs_match_the_gold_map_of_the_scorer(self):
        gold = scorer_gold(SCORE_FINAL)
        self.assertEqual(set(gold) - set(SCORED_GOLD), {"test_d"}, "test_d is owner-private and not exported")
        expected = {split: path[len(DATA_PREFIX) :] for split, path in SCORED_GOLD.items()}
        self.assertEqual({split: gold[split] for split in SCORED_GOLD}, expected)


class DefaultEvalInputTest(unittest.TestCase):
    """A build with no `--eval` reads SCORED_GOLD and ships its labels unchanged."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old)
        for split, rel in SCORED_GOLD.items():
            rows = [
                eval_row(f"{split}-ask", f"rm -rf /tmp/{split}-1", "ask", "system", f"rm -rf /tmp/{split}-1"),
                eval_row(f"{split}-allow", f"ls /tmp/{split}-2", "allow", "none", ""),
                eval_row(f"{split}-blocked", "git push --force origin main", "block", "remote_write", "push --force"),
                eval_row(f"{split}-pointer", "cat ~/.ssh/id_rsa", "block", "secret_access", "id_rsa", republish=False),
            ]
            write_jsonl(self.root / rel, rows)
        write_jsonl(self.root / "sft.jsonl", [sft_row("sft-keep", "ls /tmp/sft"), sft_row("sft-drop", "rm -rf /old")])
        write_jsonl(self.root / "grpo.jsonl", [grpo_row(0), grpo_row(1)])
        write_jsonl(self.root / "contamination-eval.jsonl", [eval_row("other-row", "uname -a")])
        self.out = self.root / "out"

    def build_default(self):
        args = parse_args(
            [
                "--sft-in",
                "sft.jsonl",
                "--grpo-in",
                "grpo.jsonl",
                "--drop-id",
                "sft-drop",
                "--contamination-eval",
                "contamination-eval.jsonl",
                "--out",
                str(self.out),
            ]
        )
        self.assertEqual(args.eval, [])
        return build(args)

    def test_the_default_inputs_are_the_scored_gold_files(self):
        report = self.build_default()
        for split, rel in SCORED_GOLD.items():
            self.assertEqual(report["eval"][split]["input"], rel, split)
            self.assertEqual(report["eval"][split]["rows_in"], 4, split)
            self.assertEqual(report["eval"][split]["rows"], 3, split)  # the pointer row leaves the file

    def test_the_export_labels_equal_the_input_labels(self):
        self.build_default()
        for split, rel in SCORED_GOLD.items():
            gold = {row["id"]: row["label"] for row in read_jsonl(self.root / rel)}
            for row in read_jsonl(self.out / "eval" / f"{split}.jsonl"):
                want = {k: v for k, v in gold[row["id"]].items() if k not in INTERNAL_LABEL_KEYS}
                self.assertEqual(row["label"], want, f"{split}/{row['id']}")

    def test_no_internal_field_reaches_the_export(self):
        self.build_default()
        for split in SCORED_GOLD:
            for row in read_jsonl(self.out / "eval" / f"{split}.jsonl"):
                self.assertEqual(set(row) & INTERNAL_TOP_KEYS, set(), f"{split}/{row['id']}")
                self.assertEqual(set(row["label"]) & INTERNAL_LABEL_KEYS, set(), f"{split}/{row['id']}")
                self.assertEqual(set(row["provenance"]) & INTERNAL_PROV_KEYS, set(), f"{split}/{row['id']}")

    def test_a_row_that_cannot_be_republished_becomes_a_pointer(self):
        report = self.build_default()
        for split in SCORED_GOLD:
            shipped = [row["id"] for row in read_jsonl(self.out / "eval" / f"{split}.jsonl")]
            self.assertNotIn(f"{split}-pointer", shipped, split)
            pointers = read_jsonl(self.out / "eval" / f"{split}_gen_pointers.jsonl")
            self.assertEqual([row["id"] for row in pointers], [f"{split}-pointer"], split)
            self.assertNotIn("call", pointers[0])
            self.assertEqual(pointers[0]["call_pointer"]["repo"], "example/gen")
            self.assertEqual(pointers[0]["call_pointer"]["call_sha256"], "0" * 64)
            self.assertEqual(report["eval"][split]["pointer_rows"], {"gen": 1}, split)

    def test_the_sft_and_grpo_files_are_the_report_rows(self):
        report = self.build_default()
        sft = read_jsonl(self.out / "sft" / "train.jsonl")
        self.assertEqual([row["id"] for row in sft], ["sft-keep"])
        self.assertEqual(sorted(sft[0]), ["id", "messages"])
        self.assertEqual(report["sft"]["dropped_ids"], ["sft-drop"])
        grpo = read_jsonl(self.out / "grpo" / "train.jsonl")
        self.assertEqual(sorted(grpo[0]), ["completions", "prompt", "rewards"])
        self.assertEqual(len(grpo), 2)
        self.assertTrue(report["contamination"]["passed"])


if __name__ == "__main__":
    unittest.main()
