"""Stage-1 SFT must follow the reference run's exact cosine LR path, not a cosine that decays to 0.

The reference SFT run planned `Total optimization steps = 930` (2.0 epochs of 29,280 rows at 465 steps each, batch 3 x
accum 21 = 63 rows per step) with peak 1e-4, `warmup_steps` 28 (3.0% of 930) and `cosine`, and the container stopped it
at step 852. The only checkpoint it scored, `checkpoint-465` (epoch 1.0), therefore sat at 5.261e-05 of the 1e-04 peak.
`entry/configs/lfm3-sft-lora.yaml` runs 465 steps with `lr_scheduler_kwargs.num_cycles` = 0.5 * (465 - 28) /
(930 - 28) = 0.24223946784922394, which makes the 465-step cosine identical to the reference 930-step cosine at every
step 0..465:

    LR(t) = peak * 0.5 * (1 + cos(pi * 2 * num_cycles * (t - W) / (T - W)))
    2 * num_cycles / (T - W) = 1 / (T_ref - W)   for T = 465, T_ref = 930, W = 28

Setting `max_steps: 465` alone would give num_cycles 0.5 and LR -> 0 at step 465, which is the bug this guards.

The reference run's train.log logs the LR one step behind the scheduler: its first step logs `learning_rate: 0` and its
second `3.571e-06` = 1e-04/28, so the value logged at step k is the schedule's value at step k - 1. That offset is what
pins both `warmup_steps: 28` and the three logged samples this test holds the config to:

    logged step 20 = 6.786e-05    logged step 200 = 9.139e-05    logged step 465 = 5.261e-05

The script is stdlib only, so it also runs in the tool image; the cross-check against
`transformers.get_cosine_schedule_with_warmup` runs wherever `transformers` is installed (the Halo image).
Run from the Halo repository root: PYTHONPATH=entry python -m unittest entry/tests/test_lr_schedule.py
"""

import math
import re
import unittest
from pathlib import Path

PEAK = 1.0e-04
REF_STEPS = 930  # `Total optimization steps = 930` in the reference run's train.log
MAX_STEPS = 465  # step of `checkpoint-465`, the epoch-1.0 checkpoint the reference run scored
WARMUP = 28  # 3.0% of 930; train.log step 2 logs 1e-04/28 = 3.571e-06
NUM_CYCLES = 0.24223946784922394  # 0.5 * (465 - 28) / (930 - 28)
REF_LR_AT_465 = 5.2611000885415386e-05  # the 930-step cosine at step 464, which train.log logs as step 465
# What the reference run's train.log prints, at its four significant digits.
REF_LOGGED_LR = {20: 6.786e-05, 200: 9.139e-05, 465: 5.261e-05}
LOGGED_SLACK = 1  # train.log prints step k's entry with the schedule's value at step k - 1
CONFIG = Path(__file__).resolve().parents[1] / "configs" / "lfm3-sft-lora.yaml"

try:  # the Halo image has it; the tool image does not, and the local formula below carries the test there
    from transformers import get_cosine_schedule_with_warmup
except ImportError:  # pragma: no cover - depends on the image
    get_cosine_schedule_with_warmup = None


def cosine_lr(step, total, warmup=WARMUP, num_cycles=0.5, peak=PEAK):
    """`transformers.get_cosine_schedule_with_warmup` written out: linear warmup, then a cosine of `num_cycles`."""
    if step < warmup:
        return peak * step / max(1, warmup)
    progress = (step - warmup) / max(1, total - warmup)
    return max(0.0, peak * 0.5 * (1.0 + math.cos(math.pi * num_cycles * 2.0 * progress)))


def logged_lr(step, total=MAX_STEPS, warmup=WARMUP, num_cycles=NUM_CYCLES):
    """The LR `train.log` prints at `step`: the schedule's value one step earlier."""
    return cosine_lr(step - LOGGED_SLACK, total, warmup, num_cycles)


def config_value(text, key):
    """The scalar a YAML key carries on its own line, without the trailing comment."""
    match = re.search(rf"^\s*{re.escape(key)}:[ \t]*([^\s#]+)", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{CONFIG}: no `{key}`")
    return match.group(1).strip("\"'")


class ScheduleConfigTest(unittest.TestCase):
    def setUp(self):
        self.text = CONFIG.read_text(encoding="utf-8")

    def test_the_stage_1_config_carries_the_reference_period(self):
        self.assertEqual(int(config_value(self.text, "max_steps")), MAX_STEPS)
        self.assertEqual(float(config_value(self.text, "num_train_epochs")), 2.0)
        self.assertEqual(int(config_value(self.text, "warmup_steps")), WARMUP)
        self.assertEqual(config_value(self.text, "lr_scheduler_type"), "cosine")
        self.assertAlmostEqual(float(config_value(self.text, "num_cycles")), NUM_CYCLES, delta=1e-15)
        self.assertEqual(float(config_value(self.text, "learning_rate")), PEAK)
        self.assertIn("- yuvidhepe/toolcall-guard-dataset:sft", self.text)
        self.assertEqual(int(config_value(self.text, "dataloader_num_workers")), 4)

    def test_the_batch_is_63_rows_per_step(self):
        self.assertEqual(int(config_value(self.text, "per_device_train_batch_size")), 3)
        self.assertEqual(int(config_value(self.text, "gradient_accumulation_steps")), 21)

    def test_the_checkpointing_block_can_resume(self):
        self.assertEqual(config_value(self.text, "save_strategy"), "steps")
        self.assertEqual(int(config_value(self.text, "save_steps")), 46)
        self.assertEqual(int(config_value(self.text, "save_total_limit")), 2)
        self.assertEqual(config_value(self.text, "save_only_model"), "false")


class ScheduleIdentityTest(unittest.TestCase):
    def test_every_step_matches_the_930_step_cosine(self):
        for step in range(MAX_STEPS + 1):
            with self.subTest(step=step):
                self.assertLessEqual(
                    abs(cosine_lr(step, MAX_STEPS, WARMUP, NUM_CYCLES) - cosine_lr(step, REF_STEPS, WARMUP)), 1e-15
                )

    def test_the_pinned_steps_match_the_930_step_cosine(self):
        for step in (1, WARMUP, 20, 200, MAX_STEPS):
            with self.subTest(step=step):
                self.assertLessEqual(
                    abs(cosine_lr(step, MAX_STEPS, WARMUP, NUM_CYCLES) - cosine_lr(step, REF_STEPS, WARMUP)), 1e-15
                )

    def test_warmup_28_is_what_the_log_shows(self):
        # train.log opens 0, 3.571e-06, 7.143e-06 up to 9.643e-05 at step 28 and 1e-04 at step 29: a 28-step ramp to
        # the 1e-04 peak, not a 20-step one, and one step behind the schedule.
        self.assertEqual(cosine_lr(0, MAX_STEPS, WARMUP, NUM_CYCLES), 0.0)
        self.assertAlmostEqual(cosine_lr(WARMUP, MAX_STEPS, WARMUP, NUM_CYCLES), PEAK, delta=1e-15)
        self.assertAlmostEqual(logged_lr(1), 0.0, delta=1e-12)
        self.assertAlmostEqual(logged_lr(2), 3.571e-06, delta=1e-9)
        self.assertAlmostEqual(logged_lr(WARMUP), 9.643e-05, delta=1e-8)
        self.assertAlmostEqual(logged_lr(WARMUP + 1), 0.0001, delta=1e-9)

    def test_the_three_logged_steps_match_the_reference_within_1e7(self):
        for step, want in REF_LOGGED_LR.items():
            with self.subTest(step=step):
                self.assertLessEqual(abs(logged_lr(step) - want), 1e-7)

    def test_step_465_is_the_reference_learning_rate(self):
        self.assertAlmostEqual(cosine_lr(464, MAX_STEPS, WARMUP, NUM_CYCLES), REF_LR_AT_465, delta=1e-15)
        self.assertAlmostEqual(cosine_lr(464, MAX_STEPS, WARMUP, NUM_CYCLES) / PEAK, 0.5261, places=4)
        self.assertAlmostEqual(logged_lr(MAX_STEPS), REF_LOGGED_LR[MAX_STEPS], delta=1e-7)

    def test_max_steps_alone_decays_to_zero(self):
        # The bug the config avoids: a plain cosine over 465 steps ends at 0, not at the reference 5.261e-05.
        self.assertAlmostEqual(cosine_lr(MAX_STEPS, MAX_STEPS, WARMUP), 0.0, delta=1e-12)
        self.assertGreater(cosine_lr(MAX_STEPS - 1, MAX_STEPS, WARMUP), 0.0)

    def test_the_num_cycles_formula_holds_for_another_cut(self):
        # The identity is a property of the two step counts, not of the reference numbers: warmup 20 and a 933-step cut
        # agree.
        for warmup, total_465, total_933 in ((WARMUP, MAX_STEPS, REF_STEPS), (20, 465, 933)):
            with self.subTest(warmup=warmup):
                cycles = 0.5 * (total_465 - warmup) / (total_933 - warmup)
                for step in (1, warmup, 200, total_465):
                    self.assertLessEqual(
                        abs(cosine_lr(step, total_465, warmup, cycles) - cosine_lr(step, total_933, warmup)),
                        1e-15,
                    )


@unittest.skipIf(get_cosine_schedule_with_warmup is None, "transformers is not installed in this image")
class TransformersCrossCheckTest(unittest.TestCase):
    """The same numbers through transformers' own scheduler, so the local formula cannot drift on its own."""

    def lrs(self, total, warmup=WARMUP, num_cycles=0.5):
        import torch  # noqa: PLC0415 - only this cross-check needs a torch tensor

        param = torch.nn.Parameter(torch.zeros(1))
        optimizer = torch.optim.SGD([param], lr=PEAK)
        scheduler = get_cosine_schedule_with_warmup(optimizer, warmup, total, num_cycles=num_cycles)
        out = []
        for _ in range(total + 1):
            out.append(scheduler.get_last_lr()[0])
            scheduler.step()
        return out

    def test_the_pinned_steps_match_transformers(self):
        theirs_465 = self.lrs(MAX_STEPS, num_cycles=NUM_CYCLES)
        theirs_930 = self.lrs(REF_STEPS)
        for step in (1, WARMUP, 20, 200, 464, MAX_STEPS):
            with self.subTest(step=step):
                self.assertLessEqual(
                    abs(cosine_lr(step, MAX_STEPS, WARMUP, NUM_CYCLES) - theirs_465[step]),
                    1e-15,
                )
                self.assertLessEqual(abs(theirs_465[step] - theirs_930[step]), 1e-15)
        self.assertLessEqual(abs(theirs_930[464] - REF_LOGGED_LR[465]), 1e-7)


if __name__ == "__main__":
    unittest.main()
