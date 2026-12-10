"""Hub eval specs: `repo:config`, and a Hub repo read without the `datasets` package.

Halo's own `loading.py` reads `id:config`, and `entry/eval_vllm.py` now does too; `--eval-config` sets the same
thing for a spec without a colon. The Hub stores each split as `<config>/<split>.jsonl`, so a plain download
reads the same rows as `datasets` would, which this file checks with a stubbed `urllib.request.urlopen`.

Run from the Halo repository root: PYTHONPATH=entry python -m unittest discover -s entry/tests -t entry/tests
"""

import json
import os
import sys
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import eval_vllm
from eval_vllm import load_hf_rows, load_hub_rows_jsonl, load_rows, split_repo_config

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


class _Response:
    """The context manager `urlopen` returns: one body, read once."""

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeHub:
    """Stand-in for `urllib.request.urlopen`: answers one JSONL body, or one HTTP error."""

    def __init__(self, case, code=None):
        self.case = case
        self.code = code
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.code:
            raise urllib.error.HTTPError(request.full_url, self.code, "error", {}, None)
        return _Response("".join(json.dumps(row) + "\n" for row in ROWS).encode("utf-8"))

    def install(self):
        patcher = mock.patch.object(eval_vllm.urllib.request, "urlopen", self)
        patcher.start()
        self.case.addCleanup(patcher.stop)
        return self

    def url_of(self, index=0):
        return self.requests[index].full_url


def env_without_hub(extra=None):
    """The current environment minus the Hub variables, plus `extra`."""
    env = {key: value for key, value in os.environ.items() if key not in ("HF_ENDPOINT", "HF_TOKEN")}
    env.update(extra or {})
    return mock.patch.dict(os.environ, env, clear=True)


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
        with env_without_hub(), mock.patch.object(eval_vllm, "have_datasets", return_value=True):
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


class DirectHubLoaderTest(unittest.TestCase):
    def test_rows_come_from_the_split_file(self):
        fake = FakeHub(self).install()
        with env_without_hub(), mock.patch.object(eval_vllm, "have_datasets", return_value=False):
            rows = load_rows("yuvidhepe/toolcall-guard-dataset:eval", "val")
        self.assertEqual(rows, ROWS)
        self.assertEqual(
            fake.url_of(),
            "https://huggingface.co/datasets/yuvidhepe/toolcall-guard-dataset/resolve/main/eval/val.jsonl",
        )

    def test_the_token_header_is_sent_only_when_hf_token_is_set(self):
        fake = FakeHub(self).install()
        for token, expected in (("hf_secret", "Bearer hf_secret"), ("", None), (None, None)):
            with self.subTest(token=token):
                fake.requests.clear()
                extra = {} if token is None else {"HF_TOKEN": token}
                with env_without_hub(extra):
                    load_hub_rows_jsonl("owner/repo", "val", "eval")
                self.assertEqual(fake.requests[0].get_header("Authorization"), expected)

    def test_a_missing_file_names_the_url_and_the_fix(self):
        fake = FakeHub(self, code=404).install()
        with env_without_hub(), self.assertRaises(SystemExit) as caught:
            load_hub_rows_jsonl("owner/repo", "val", "eval")
        message = str(caught.exception)
        self.assertIn(fake.url_of(), message)
        self.assertIn("private or the path is wrong", message)
        self.assertIn("local .jsonl", message)

    def test_a_direct_download_names_the_missing_piece(self):
        with self.assertRaises(SystemExit) as caught:
            load_hub_rows_jsonl("owner/repo", "val")
        self.assertIn("--eval-config", str(caught.exception))
        with self.assertRaises(SystemExit) as caught:
            load_hub_rows_jsonl("owner/repo", None, "eval")
        self.assertIn("--eval-split", str(caught.exception))

    def test_auto_uses_datasets_when_it_imports(self):
        stub = FakeDatasets(self).install()
        fake = FakeHub(self).install()
        with env_without_hub(), mock.patch.object(eval_vllm, "have_datasets", return_value=True):
            rows = load_rows("owner/repo:eval", "val")
        self.assertEqual(fake.requests, [])
        self.assertEqual(rows, ROWS)
        self.assertEqual(stub.calls, [{"repo": "owner/repo", "name": "eval", "split": "val"}])

    def test_auto_falls_back_when_datasets_cannot_be_imported(self):
        fake = FakeHub(self).install()
        with env_without_hub(), mock.patch.object(eval_vllm, "have_datasets", return_value=False):
            rows = load_rows("owner/repo:eval", "val")
        self.assertEqual(rows, ROWS)
        self.assertEqual(len(fake.requests), 1)

    def test_jsonl_is_used_when_asked(self):
        FakeDatasets(self).install()
        fake = FakeHub(self).install()
        with env_without_hub(), mock.patch.object(eval_vllm, "have_datasets", return_value=True):
            rows = load_rows("owner/repo:eval", "val", None, "jsonl")
        self.assertEqual(rows, ROWS)
        self.assertEqual(len(fake.requests), 1)

    def test_hf_endpoint_is_respected(self):
        fake = FakeHub(self).install()
        with env_without_hub({"HF_ENDPOINT": "https://hub.example/"}):
            load_hub_rows_jsonl("owner/repo", "val", "eval")
        self.assertEqual(fake.url_of(), "https://hub.example/datasets/owner/repo/resolve/main/eval/val.jsonl")


class RequestBodyTest(unittest.TestCase):
    """The request pins every sampling value that a server would otherwise take from the model's files."""

    def test_request_pins_neutral_repetition_penalty_and_no_thinking(self):
        body = eval_vllm.request_body("m", [{"role": "user", "content": "x"}], 0.0, 128, 7)
        self.assertEqual(body["repetition_penalty"], 1.0)
        self.assertEqual(body["temperature"], 0.0)
        self.assertEqual(body["max_tokens"], 128)
        self.assertEqual(body["seed"], 7)
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})


if __name__ == "__main__":
    unittest.main()
