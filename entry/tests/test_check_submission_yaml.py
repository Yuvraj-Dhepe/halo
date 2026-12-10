"""Tests for entry/scripts/check_submission_yaml.py.

Each test writes a small manifest to a temporary folder and runs the script as
a subprocess, so what the test reads is what a person sees: the exit code and
the JSON report on stdout. The fixtures are text, not parsed YAML, because the
script's job is to read the file the way the judges' tooling does.

Run from the Halo repository root:
PYTHONPATH=entry python -m unittest discover -s entry/tests -t entry/tests
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_submission_yaml.py"

RUN_LINE = (
    'run: {command: "bash entry/run.sh", config: "entry/configs/lfm3-sft-lora.yaml", '
    'gpus: 1, hardware: "H100", minutes: 43}'
)
EXTRA_LINE = 'extra: {model: "LiquidAI/LFM3-1.7B"}'
WRITEUP_LINE = 'writeup: ""'
FINAL_LINE = "final_review: false"
FINETUNE_POST_LINE = '  post: ""   # the post on X, required when final_review is true'

GOOD_POST = "https://x.com/owner/status/1234567890"
GOOD_WRITEUP = "https://huggingface.co/spaces/owner/demo"

BASE = """\
schema: 1
track: "ft-hf"
partner_tracks: ["modal", "nebius"]
title: "A title"
description: "A description"
base_commit: "d18283633f241412d888c2d9a3c3858698be38bd"
run: {command: "bash entry/run.sh", config: "entry/configs/lfm3-sft-lora.yaml", gpus: 1, hardware: "H100", minutes: 43}
result:
  metric: "cost-weighted error"
  unit: "points"
  baseline: 341.83
  value: 13.61
  repeats: 3
  seed: 44
  conditions: "greedy decoding"
  points:
    - {label: "val", baseline: 320.33, value: 14.71}
    - {label: "test a", baseline: 320.07, value: 22.28}
optimization: {category: "", dataset: "", subset: "", dataset_reason: "", post: ""}
finetune:
  checkpoint: "owner/model"
  recipe: "entry/configs/lfm3-sft-lora.yaml"
  command: "bash entry/run.sh"
  dataset: "owner/dataset"
  dataset_code: "entry/guarddata"
  generated_with:
    - "nebius: a model"
  eval_command: "bash entry/eval.sh"
  eval_data: "owner/eval"
  post: ""   # the post on X, required when final_review is true
partner: {used: "Modal", url: "", video: ""}
final_review: false
trajectories: []
builds_on:
  - "Halo: https://github.com/whitecircle/halo"
writeup: ""
artifacts: []
agents:
  - {name: "an agent", model: "a model"}
notes: ""
limitations: ""
extra: {model: "LiquidAI/LFM3-1.7B"}
"""

TEMPLATE = """\
schema: 1
track: ""
partner_tracks: []
title: ""
description: ""
base_commit: ""
run: {command: "", config: "", gpus: 1, hardware: "", minutes: null}
result:
  metric: ""
  unit: ""
  baseline: null
  value: null
  repeats: null
  seed: null
  conditions: ""
  points: []
optimization: {category: "", dataset: "", subset: "", dataset_reason: "", post: ""}
finetune:
  checkpoint: ""
  recipe: ""
  command: ""
  dataset: ""
  dataset_code: ""
  generated_with: []
  eval_command: ""
  eval_data: ""
  post: ""
partner: {used: "", url: "", video: ""}
final_review: false
trajectories: []
builds_on: []
writeup: ""
artifacts: []
agents:
  - {name: "", model: ""}
notes: ""
limitations: ""
extra: {}
"""


def errors_of(report):
    """Join a report's violations into one string a test can search."""
    return " | ".join(report.get("errors", []))


def check_names(report):
    """Return the names of the checks a report holds."""
    return [check["name"] for check in report.get("checks", [])]


def marked_final(text, post=None, writeup=GOOD_WRITEUP):
    """Return the manifest marked final, with a writeup and an optional post."""
    out = text.replace(FINAL_LINE, "final_review: true").replace(WRITEUP_LINE, f'writeup: "{writeup}"')
    if post is not None:
        out = out.replace(FINETUNE_POST_LINE, f'  post: "{post}"')
    return out


class ValidatorTest(unittest.TestCase):
    """One temporary folder per test, one subprocess per run."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def run_argv(self, argv):
        """Run the script with these arguments and return (exit code, report, output)."""
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *argv],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        report = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return proc.returncode, report, proc.stdout + proc.stderr

    def run_check(self, text, *args, template=None):
        """Write the manifest and the template, run the script, return (exit code, report, output)."""
        manifest = self.dir / "submission.yaml"
        manifest.write_text(text, encoding="utf-8")
        argv = [str(manifest)]
        if template is not None:
            template_path = self.dir / "template.yaml"
            template_path.write_text(template, encoding="utf-8")
            argv += ["--template", str(template_path)]
        argv += list(args)
        return self.run_argv(argv)


class PassingManifestTest(ValidatorTest):
    def test_a_filled_non_final_manifest_passes(self):
        code, report, output = self.run_check(BASE)
        self.assertEqual(code, 0, output)
        self.assertTrue(report["passed"])
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])

    def test_the_run_command_reports_every_check(self):
        code, report, output = self.run_check(BASE)
        self.assertEqual(code, 0, output)
        self.assertIn("yaml_parses", check_names(report))
        self.assertIn("schema_is_1", check_names(report))
        self.assertIn("hardware_is_allowed", check_names(report))
        self.assertIn("extra_values_are_strings", check_names(report))
        self.assertIn("final_review_is_boolean", check_names(report))

    def test_the_manifest_is_left_alone(self):
        before = BASE
        path = self.dir / "submission.yaml"
        path.write_text(before, encoding="utf-8")
        self.run_argv([str(path), "--final"])
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_a_missing_file_exits_1(self):
        code, report, output = self.run_argv([str(self.dir / "absent.yaml")])
        self.assertEqual(code, 1, output)
        self.assertIn("file not found", errors_of(report))

    def test_a_manifest_that_is_not_a_mapping_fails(self):
        code, report, output = self.run_check("just a string\n")
        self.assertEqual(code, 1, output)
        self.assertIn("manifest_is_mapping", errors_of(report))


class StructureTest(ValidatorTest):
    def test_a_missing_key_fails_and_names_it(self):
        text = BASE.replace(WRITEUP_LINE, "")
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("writeup", errors_of(report))

    def test_an_extra_key_fails_and_names_it(self):
        text = BASE + "reviewed: true\n"
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("reviewed", errors_of(report))

    def test_a_renamed_key_fails_and_names_both_names(self):
        text = BASE.replace(WRITEUP_LINE, 'write_up: ""')
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("writeup", errors_of(report))
        self.assertIn("write_up", errors_of(report))

    def test_a_nested_missing_key_fails_and_names_the_path(self):
        text = BASE.replace('  unit: "points"\n', "")
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("result.unit", errors_of(report))

    def test_broken_yaml_fails_with_the_line(self):
        text = 'schema: 1\nrun:\n\tcommand: "bash entry/run.sh"\n'
        code, report, output = self.run_check(text)
        self.assertEqual(code, 1, output)
        self.assertIn("yaml_parses", errors_of(report))
        self.assertIn("line 3", errors_of(report))

    def test_a_non_string_under_extra_fails_and_names_the_key(self):
        text = BASE.replace(EXTRA_LINE, 'extra: {model: "LiquidAI/LFM3-1.7B", seed: 44}')
        code, report, output = self.run_check(text)
        self.assertEqual(code, 1, output)
        self.assertIn("extra.seed", errors_of(report))

    def test_a_mapping_that_is_not_a_mapping_under_extra_fails(self):
        text = BASE.replace(EXTRA_LINE, 'extra: "LiquidAI/LFM3-1.7B"')
        code, report, output = self.run_check(text)
        self.assertEqual(code, 1, output)
        self.assertIn("extra_values_are_strings", errors_of(report))


class TemplateTest(ValidatorTest):
    def test_a_template_that_matches_passes(self):
        code, report, output = self.run_check(BASE, template=TEMPLATE)
        self.assertEqual(code, 0, output)
        self.assertIn("template_keys_are_present", check_names(report))
        self.assertIn("template_keys_are_known", check_names(report))
        self.assertIn("template_types_are_kept", check_names(report))

    def test_an_empty_template_list_is_not_compared(self):
        # points, builds_on and generated_with hold items the template lists as empty,
        # so their keys are the submission's own and are never called extra.
        code, report, output = self.run_check(BASE, template=TEMPLATE)
        self.assertEqual(code, 0, output)
        errors = errors_of(report)
        self.assertNotIn("points", errors)
        self.assertNotIn("builds_on", errors)
        self.assertNotIn("generated_with", errors)

    def test_an_extra_key_in_a_list_item_fails_and_names_the_path(self):
        text = BASE.replace(
            '  - {name: "an agent", model: "a model"}', '  - {name: "an agent", model: "a model", version: "2"}'
        )
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("agents.version", errors_of(report))

    def test_a_scalar_where_the_template_has_a_mapping_fails(self):
        text = BASE.replace(RUN_LINE, 'run: "bash entry/run.sh"')
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("template_types_are_kept", errors_of(report))
        self.assertIn("run", errors_of(report))

    def test_a_list_where_the_template_has_a_mapping_fails(self):
        text = BASE.replace(RUN_LINE, "run: [1, 2]")
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 1, output)
        self.assertIn("run", errors_of(report))
        self.assertIn("template_types_are_kept", errors_of(report))

    def test_extra_keys_are_free(self):
        text = BASE.replace(EXTRA_LINE, 'extra: {model: "LiquidAI/LFM3-1.7B", reference_row: "a-row"}')
        code, report, output = self.run_check(text, template=TEMPLATE)
        self.assertEqual(code, 0, output)

    def test_a_missing_template_exits_2(self):
        manifest = self.dir / "submission.yaml"
        manifest.write_text(BASE, encoding="utf-8")
        code, _report, output = self.run_argv([str(manifest), "--template", str(self.dir / "absent.yaml")])
        self.assertEqual(code, 2, output)
        self.assertIn("template not found", output)


class FinalStateTest(ValidatorTest):
    def test_final_with_an_empty_finetune_post_fails(self):
        code, report, output = self.run_check(marked_final(BASE))
        self.assertEqual(code, 1, output)
        self.assertIn("finetune.post", errors_of(report))

    def test_a_post_of_the_wrong_shape_fails(self):
        bad_posts = (
            "https://x.com/owner",
            "https://x.com/owner/status/",
            "https://x.com/owner/status/abc",
            "http://x.com/owner/status/1234567890",
            "x.com/owner/status/1234567890",
            "https://mastodon.social/@owner/1234567890",
        )
        for post in bad_posts:
            with self.subTest(post=post):
                code, report, output = self.run_check(marked_final(BASE, post=post))
                self.assertEqual(code, 1, output)
                self.assertIn("finetune.post", errors_of(report))

    def test_a_post_and_a_writeup_pass(self):
        code, report, output = self.run_check(marked_final(BASE, post=GOOD_POST))
        self.assertEqual(code, 0, output)
        self.assertEqual(report["errors"], [])

    def test_a_twitter_post_passes(self):
        post = "https://twitter.com/owner/status/1234567890"
        code, report, output = self.run_check(marked_final(BASE, post=post))
        self.assertEqual(code, 0, output)

    def test_final_needs_an_https_writeup(self):
        text = marked_final(BASE, post=GOOD_POST, writeup="http://example.test/writeup")
        code, report, output = self.run_check(text)
        self.assertEqual(code, 1, output)
        self.assertIn("writeup", errors_of(report))

    def test_an_optimization_track_needs_no_finetune_post(self):
        # The track check still asks for ft-hf, so the run fails on that name only:
        # what this test holds is that no post is required for a track that is not ft-.
        text = marked_final(BASE.replace('track: "ft-hf"', 'track: "opt-hf"'))
        code, report, output = self.run_check(text)
        self.assertEqual(code, 1, output)
        self.assertIn("track_is_ft_hf", errors_of(report))
        self.assertNotIn("finetune_post_is_x_status", check_names(report))

    def test_the_final_flag_on_a_non_final_manifest_fails(self):
        code, report, output = self.run_check(BASE, "--final")
        self.assertEqual(code, 1, output)
        self.assertIn("final_review", errors_of(report))

    def test_the_final_flag_on_a_final_manifest_passes(self):
        code, report, output = self.run_check(marked_final(BASE, post=GOOD_POST), "--final")
        self.assertEqual(code, 0, output)

    def test_a_filled_post_while_not_final_is_a_warning(self):
        text = BASE.replace(FINETUNE_POST_LINE, f'  post: "{GOOD_POST}"')
        code, report, output = self.run_check(text)
        self.assertEqual(code, 0, output)
        self.assertEqual(report["errors"], [])
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("finetune.post", report["warnings"][0])


if __name__ == "__main__":
    unittest.main()
