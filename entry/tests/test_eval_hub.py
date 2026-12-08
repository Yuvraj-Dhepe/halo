"""T73: `repo:config` eval specs, so `yuvidhepe/toolcall-guard-dataset:eval` scores with `--eval-split val`.

Halo's own `loading.py` reads `id:config`; `entry/eval_vllm.py` now does too, and `--eval-config` sets the same thing
for a spec without a colon. The `datasets` package is absent from the tool image, so a stub module records the call.

Run from the Halo repository root: PYTHONPATH=entry python -m unittest entry/tests/test_eval_hub.py
"""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

from eval_vllm import load_hf_rows, load_rows, split_repo_config

ROWS = [
    {"id": "fixture:g01", "call": {"kind": "shell", "tool_name": "Bash", "args": {"command": "ls"}}, "label": None},
    {"id": "fixture:g02", "call": {"kind": "other", "tool_name": "mcp", "args": {}}, "label": None},
]


class FakeDatasets:
    """Stand-in for the `datasets` module: records each load_dataset call, or raises a chosen error."""

    def __init__(self, case, error=None):
        self.case = case
        self.error = error
        self.calls = []

    def install(self):
        module = types.ModuleType("datasets")

        def load_dataset(repo, name=None, split=None, **kwargs):
            self.calls.append({"repo": repo, "name": name, "split": split, **kwargs})
            if self.error:
                raise ValueError(self.error)
            return [dict(row) for row in ROWS]

        module.load_dataset = load_dataset
        module.get_dataset_config_names = lambda repo: ["eval", "grpo", "sft"]
        module.get_dataset_split_names = lambda repo, config: ["val", "val_r", "test_a", "test_b", "test_c"]
        self.previous = sys.modules.get("datasets")
        sys.modules["datasets"] = module
        self.case.addCleanup(self.restore)
        return self

    def restore(self):
        if self.previous is None:
            sys.modules.pop("datasets", None)
        else:
            sys.modules["datasets"] = self.previous


class SplitRepoConfigTest(unittest.TestCase):
    def test_repo_with_config(self):
        self.assertEqual(
            split_repo_config("yuvidhepe/toolcall-guard-dataset:eval"), ("yuvidhepe/toolcall-guard-dataset", "eval")
        )

    def test_repo_without_config(self):
        self.assertEqual(
            split_repo_config("yuvidhepe/toolcall-guard-dataset"), ("yuvidhepe/toolcall-guard-dataset", None)
        )

    def test_explicit_config_wins(self):
        self.assertEqual(split_repo_config("owner/repo", "sft"), ("owner/repo", "sft"))

    def test_a_path_is_never_split(self):
        for spec in ("data/processed/splits/val.jsonl", "/abs/val.jsonl", "./val.jsonl", "~/val.jsonl"):
            with self.subTest(spec=spec):
                self.assertEqual(split_repo_config(spec), (spec, None))

    def test_a_config_holding_a_slash_is_left_alone(self):
        spec = "owner/repo:a/b"
        self.assertEqual(split_repo_config(spec), (spec, None))


class LoadHfRowsTest(unittest.TestCase):
    def test_config_from_the_spec_selects_the_hub_config_and_split(self):
        fake = FakeDatasets(self).install()
        rows = load_hf_rows("yuvidhepe/toolcall-guard-dataset:eval", "val")
        self.assertEqual(fake.calls, [{"repo": "yuvidhepe/toolcall-guard-dataset", "name": "eval", "split": "val"}])
        self.assertEqual(rows, ROWS)

    def test_eval_config_flag_sets_the_same_thing(self):
        fake = FakeDatasets(self).install()
        load_rows("yuvidhepe/toolcall-guard-dataset", "val_r", "eval")
        self.assertEqual(fake.calls, [{"repo": "yuvidhepe/toolcall-guard-dataset", "name": "eval", "split": "val_r"}])

    def test_no_config_keeps_the_old_call(self):
        fake = FakeDatasets(self).install()
        load_hf_rows("yuvidhepe/toolcall-guard-dataset", "train")
        self.assertEqual(fake.calls, [{"repo": "yuvidhepe/toolcall-guard-dataset", "name": None, "split": "train"}])

    def test_an_unknown_split_names_the_ones_the_repo_has(self):
        FakeDatasets(self, error="Unknown split 'nope'. Should be one of ['train']").install()
        with self.assertRaises(SystemExit) as caught:
            load_hf_rows("yuvidhepe/toolcall-guard-dataset:eval", "nope")
        message = str(caught.exception)
        self.assertIn("configs: ['eval', 'grpo', 'sft']", message)
        self.assertIn("val_r", message)

    def test_a_local_file_wins_over_the_hub(self):
        fake = FakeDatasets(self).install()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "val.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in ROWS), encoding="utf-8")
            self.assertEqual(load_rows(str(path), "val"), ROWS)
        self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
