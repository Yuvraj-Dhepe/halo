"""The spend ledger: reserve, settle, adjust, status, the file lock, the CLI and the live runner wiring."""

import contextlib
import io
import json
import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
CREDITS = ROOT / "configs" / "data" / "credits.json"
# The caps file is account data and is not in this repo, so the tests that read it skip without it.
HAVE_CREDITS = CREDITS.exists()
SKIP_NO_CAPS = unittest.skipUnless(HAVE_CREDITS, "needs the private caps file")
CONFIG = ROOT / "configs" / "data" / "teachers.json"
GUIDE = ROOT / "policy" / "LABELING-GUIDE.md"
FIXTURE3 = Path(__file__).parent / "fixtures" / "batch1_sample3.jsonl"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def caps(providers, envelopes=None):
    return {
        "providers": {p: {"cap_usd": c, "note": "", "source": ""} for p, c in providers.items()},
        "envelopes": {e: {"caps": v, "note": "", "source": ""} for e, v in (envelopes or {}).items()},
    }


def rows_of(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


def append_many(path, n):
    """One writer process of the lock test: n small corrections on one provider."""
    from guarddata import ledger

    for i in range(n):
        ledger.adjust("nebius", 0.01, f"worker {os.getpid()} row {i}", path=path)


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "spend.jsonl"
        self.caps = caps({"nebius": 10.0, "mistral": 5.0}, {"stage2-a": {"nebius": 1.0, "mistral": 1.0}})

    def reserve(self, est, run_id="run-1", provider="nebius", envelope=None, warn=False):
        from guarddata import ledger

        return ledger.reserve(provider, run_id, est, envelope=envelope, path=self.path, caps=self.caps, warn=warn)

    def settle(self, actual, run_id="run-1", note="", warn=False):
        from guarddata import ledger

        return ledger.settle(run_id, actual, note=note, path=self.path, warn=warn)

    def status(self):
        from guarddata import ledger

        return ledger.status(path=self.path, caps=self.caps)


class RefusalTest(LedgerCase):
    def test_the_s0_1_done_check_refuses_a_job_over_its_envelope(self):
        """A done check: a job with a 0.01 USD envelope is refused by reserve."""
        from guarddata import ledger

        self.caps = caps({"nebius": 10.0}, {"tiny": {"nebius": 0.01}})
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.02, envelope="tiny")
        self.assertIn("envelope", str(cm.exception))
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["refused"])
        self.assertEqual(recs[0]["usd"], 0.0)
        self.assertEqual(recs[0]["est_usd"], 0.02)
        self.assertIn("envelope", recs[0]["note"])

    def test_an_exact_fit_passes_and_one_cent_more_is_refused(self):
        from guarddata import ledger

        self.caps = caps({"nebius": 10.0}, {"tiny": {"nebius": 0.01}})
        self.reserve(0.01, envelope="tiny")
        with self.assertRaises(ledger.LedgerRefused):
            self.reserve(0.01, run_id="run-2", envelope="tiny")

    def test_over_the_provider_cap_is_refused(self):
        from guarddata import ledger

        self.reserve(6.0)
        self.reserve(4.0, run_id="run-2")
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.01, run_id="run-3")
        self.assertIn("cap", str(cm.exception))
        self.assertEqual(len([r for r in rows_of(self.path) if r["kind"] == "reserve"]), 2)

    def test_over_the_envelope_cap_is_refused_though_the_provider_has_room(self):
        from guarddata import ledger

        self.reserve(0.9, envelope="stage2-a")
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.2, run_id="run-2", envelope="stage2-a")
        self.assertIn("stage2-a", str(cm.exception))
        self.reserve(0.2, run_id="run-3")  # no envelope: the provider cap still has room

    def test_a_duplicate_open_run_id_is_refused_and_reusable_after_settle(self):
        from guarddata import ledger

        self.reserve(0.5)
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.1)
        self.assertIn("open reserve", str(cm.exception))
        self.settle(0.2)
        self.reserve(0.1)  # closed, so the id is free again

    def test_an_unknown_provider_or_envelope_is_refused(self):
        from guarddata import ledger

        for kwargs in ({"provider": "openrouter"}, {"envelope": "stage9"}):
            with self.subTest(**kwargs):
                with self.assertRaises(ledger.LedgerRefused):
                    self.reserve(0.1, **kwargs)

    def test_a_negative_estimate_is_a_plain_error(self):
        from guarddata import ledger

        with self.assertRaises(ledger.LedgerError):
            self.reserve(-1.0)


class SettleTest(LedgerCase):
    def test_settle_closes_the_reserve_and_status_math_holds(self):
        self.reserve(1.0, envelope="stage2-a")
        st = self.status()
        self.assertEqual(st["providers"]["nebius"], {"cap": 10.0, "spent": 0.0, "reserved": 1.0, "left": 9.0})
        self.settle(0.4)
        st = self.status()
        self.assertEqual(st["providers"]["nebius"], {"cap": 10.0, "spent": 0.4, "reserved": 0.0, "left": 9.6})
        self.assertEqual(st["envelopes"]["stage2-a"]["providers"]["nebius"],
                         {"cap": 1.0, "spent": 0.4, "reserved": 0.0, "left": 0.6})  # fmt: skip

    def test_settle_copies_the_envelope_of_its_reserve(self):
        self.reserve(1.0, envelope="stage2-a")
        row = self.settle(0.4)
        self.assertEqual(row["envelope"], "stage2-a")
        self.assertEqual(row["est_usd"], 1.0)
        self.assertEqual(row["provider"], "nebius")

    def test_settle_of_an_unknown_run_id_raises(self):
        from guarddata import ledger

        with self.assertRaises(ledger.LedgerError):
            self.settle(1.0, run_id="never-reserved")

    def test_settle_warns_when_actual_passes_one_and_a_half_times_the_estimate(self):
        self.reserve(1.0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.settle(1.6, warn=True)
        self.assertIn("1.5", err.getvalue())

    def test_settle_is_quiet_within_one_and_a_half_times_the_estimate(self):
        self.reserve(1.0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.settle(1.4, warn=True)
        self.assertEqual(err.getvalue(), "")

    def test_reserve_warns_above_seventy_percent_of_the_cap(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.reserve(6.9, warn=True)
        self.assertEqual(err.getvalue(), "")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.reserve(0.2, run_id="run-2", warn=True)
        self.assertIn("70%", err.getvalue())

    def test_adjust_adds_past_spend_with_or_without_an_envelope(self):
        from guarddata import ledger

        ledger.adjust("nebius", 0.5, "past spend", path=self.path, caps=self.caps)
        ledger.adjust("nebius", 0.34, "stage 1", envelope="stage2-a", path=self.path, caps=self.caps)
        st = self.status()
        self.assertEqual(st["providers"]["nebius"]["spent"], 0.84)
        self.assertEqual(st["envelopes"]["stage2-a"]["providers"]["nebius"]["spent"], 0.34)
        with self.assertRaises(ledger.LedgerError):
            ledger.adjust("nebius", 0.1, "x", envelope="stage9", path=self.path, caps=self.caps)


class StatusTest(LedgerCase):
    @SKIP_NO_CAPS
    def test_a_reserve_that_fits_its_envelope_but_passes_the_parent_cap_is_refused(self):
        """A child envelope counts inside `labels`; the parent cap stops a run the child cap lets through."""
        from guarddata import ledger

        real = json.loads(CREDITS.read_text())
        self.caps = real
        ledger.adjust("mistral", 80.0, "past label spend", envelope="labels", path=self.path, caps=real)
        self.reserve(5.0, run_id="child-ok", provider="mistral", envelope="stage3-e17")  # 85 of 90 on labels
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(6.0, run_id="child-over", provider="mistral", envelope="stage3-e17")  # fits 13, not 90
        self.assertIn("parent envelope labels", str(cm.exception))
        self.assertEqual(rows_of(self.path)[-1]["kind"], "refused")

    @SKIP_NO_CAPS
    def test_an_envelope_without_a_parent_ignores_the_parent_cap(self):
        from guarddata import ledger

        real = json.loads(CREDITS.read_text())
        self.caps = real
        ledger.adjust("mistral", 89.0, "past label spend", envelope="labels", path=self.path, caps=real)
        self.reserve(0.1, run_id="plain", provider="mistral", envelope="stage2-c")  # stage2-c is not within labels
        self.reserve(1.0, run_id="inside", provider="mistral", envelope="stage3-e17")  # 90 exactly

    @SKIP_NO_CAPS
    def test_status_of_a_parent_includes_its_children(self):
        from guarddata import ledger

        real = json.loads(CREDITS.read_text())
        self.caps = real
        ledger.adjust("nebius", 2.0, "own", envelope="labels", path=self.path, caps=real)
        self.reserve(1.5, run_id="child", provider="nebius", envelope="stage3-e17")
        self.settle(1.0, run_id="child")
        self.reserve(0.5, run_id="open", provider="nebius", envelope="stage3-e17")
        labels = self.status()["envelopes"]["labels"]["providers"]["nebius"]
        self.assertEqual((labels["spent"], labels["reserved"]), (3.0, 0.5))
        child = self.status()["envelopes"]["stage3-e17"]["providers"]["nebius"]
        self.assertEqual((child["spent"], child["reserved"]), (1.0, 0.5))

    @SKIP_NO_CAPS
    def test_status_lists_every_provider_and_every_envelope_of_the_real_config(self):
        from guarddata import ledger

        st = ledger.status(path=self.dir / "empty.jsonl", caps=json.loads(CREDITS.read_text()))
        self.assertEqual(
            list(st["providers"]),
            ["modal_personal", "modal_team", "hf_jobs", "nebius", "mistral", "white_circle", "openrouter"],
        )
        self.assertEqual(
            list(st["envelopes"]),
            [
                "stage1",
                "stage2-a",
                "stage2-c",
                "stage2-e",
                "stage2-f",
                "stage2-g",
                "labels",
                "stage2-h",
                "stage3-e17",
                "stage3-e19",
                "stage3-e20",
                "stage3-e28",
                "stage3-e31",
                "stage4-e33",
                "stage4-e21",
                "stage4-e22",
                "stage4-e23",
                "prep-sft-smoke",
                "stage5-e34",
                "stage5-e35",
                "stage5-e36",
                "stage5-e37",
                "stage5-e39",
                "stage5-guide25",
                "stage5-general",
                "stage5-replay5",
                "stage5-overask",
                "stage6-e60",
                "stage6-e62",
                "stage6-e63",
                "stage6-e64",
                "stage6-e65",
                "stage7-e66",
                "stage7-e67",
                "stage7-e68",
                "stage7-e70",
                "stage7-e71",
                "stage7-e72",
                "stage7-p4-grpo",
                "prep-s89",
                "stage8-e74",
                "stage8-e75",
                "stage8-e76",
                "stage8-e78",
                "stage8-e79",
                "arms-mmbert",
                "arms-julia",
                "guard-live-test",
            ],
        )
        self.assertEqual(st["providers"]["modal_personal"]["cap"], 30.0)
        self.assertEqual(st["providers"]["modal_team"]["cap"], 90.0)
        self.assertEqual(st["envelopes"]["stage2-a"]["providers"]["modal"]["cap"], 1.0)
        self.assertEqual(st["envelopes"]["stage2-e"]["providers"]["nebius"]["cap"], 0.2)
        self.assertEqual(st["envelopes"]["stage2-e"]["providers"]["mistral"]["cap"], 0.2)
        self.assertEqual(st["envelopes"]["stage2-f"]["providers"]["nebius"]["cap"], 0.1)
        self.assertEqual(st["envelopes"]["stage2-f"]["providers"]["mistral"]["cap"], 0.15)
        self.assertEqual(st["envelopes"]["labels"]["providers"]["nebius"]["cap"], 100.0)
        self.assertEqual(st["envelopes"]["labels"]["providers"]["mistral"]["cap"], 90.0)
        self.assertFalse((self.dir / "empty.jsonl").exists())

    @SKIP_NO_CAPS
    def test_the_seed_puts_past_modal_spend_on_the_personal_account(self):
        from guarddata import ledger

        caps_obj = json.loads(CREDITS.read_text())
        seed = [r for r in ledger.rows(ROOT / "ledger" / "spend.jsonl")
                if r["kind"] == "adjust" and r["note"].startswith("estimate from design section 16")]  # fmt: skip
        self.assertEqual(len(seed), 7)
        self.assertNotIn("modal", {r["provider"] for r in seed})  # the alias is resolved when a row is written
        path = self.dir / "seed.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in seed))
        st = ledger.status(path=path, caps=caps_obj)
        self.assertEqual(st["providers"]["modal_personal"]["spent"], 9.8)
        self.assertEqual(st["providers"]["modal_team"]["spent"], 0.0)
        self.assertEqual(st["providers"]["nebius"]["spent"], 0.73)
        self.assertEqual(st["providers"]["mistral"]["spent"], 1.27)
        self.assertEqual(st["envelopes"]["stage1"]["providers"]["modal"]["spent"], 0.34)

    def test_a_non_finite_amount_is_rejected(self):
        from guarddata import ledger

        checks = (lambda: self.reserve(float("inf")), lambda: self.settle(float("nan")))
        for check in checks:
            with self.assertRaises(ledger.LedgerError) as cm:
                check()
            self.assertNotIsInstance(cm.exception, ledger.LedgerRefused)  # a value error, not a cap refusal
        self.assertFalse(self.path.exists())

    def test_rows_carry_a_utc_time_and_the_commit(self):

        with mock.patch.dict(os.environ, {"GIT_COMMIT": COMMIT}, clear=False):
            row = self.reserve(0.1, envelope="stage2-a")
        self.assertTrue(row["ts"].endswith("Z"))
        self.assertEqual(row["git_commit"], COMMIT)
        self.assertEqual(row["kind"], "reserve")
        self.assertEqual(set(row), {"ts", "kind", "provider", "run_id", "usd", "envelope", "note", "git_commit",
                                    "est_usd"})  # fmt: skip


class ModalAccountsTest(LedgerCase):
    """Two Modal accounts: separate provider caps, one envelope counted over both, `modal` as the alias."""

    def setUp(self):
        super().setUp()
        self.caps = {
            "providers": {
                "modal_personal": {"cap_usd": 21, "note": "", "source": ""},
                "modal_team": {"cap_usd": 90, "note": "", "source": ""},
            },
            "aliases": {"modal": "modal_personal"},
            "groups": {"modal": ["modal_personal", "modal_team"]},
            "envelopes": {"stage2-a": {"caps": {"modal": 1}, "note": "", "source": ""}},
        }

    def test_the_modal_alias_resolves_to_the_personal_account(self):
        row = self.reserve(0.5, provider="modal", envelope="stage2-a")
        self.assertEqual(row["provider"], "modal_personal")
        st = self.status()
        self.assertEqual(st["providers"]["modal_personal"]["reserved"], 0.5)
        self.assertEqual(st["providers"]["modal_team"]["reserved"], 0.0)
        self.assertEqual(st["envelopes"]["stage2-a"]["providers"]["modal"]["reserved"], 0.5)

    def test_the_alias_works_on_adjust_too(self):
        from guarddata import ledger

        row = ledger.adjust("modal", 2.0, "past spend", path=self.path, caps=self.caps)
        self.assertEqual(row["provider"], "modal_personal")
        self.assertEqual(self.status()["providers"]["modal_personal"]["spent"], 2.0)

    def test_a_stored_alias_row_counts_on_the_account_it_names(self):
        row = {"ts": "2026-12-06T00:00:00Z", "kind": "adjust", "provider": "modal", "run_id": "", "usd": 2.0,
               "envelope": "", "note": "written before the alias existed"}  # fmt: skip
        self.path.write_text(json.dumps(row) + "\n")
        self.assertEqual(self.status()["providers"]["modal_personal"]["spent"], 2.0)

    def test_each_modal_account_has_its_own_cap(self):
        from guarddata import ledger

        self.reserve(21.0, provider="modal_personal")
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.01, run_id="run-2", provider="modal_personal")
        self.assertIn("modal_personal", str(cm.exception))
        self.reserve(90.0, run_id="run-3", provider="modal_team")

    def test_the_modal_envelope_counts_both_accounts_together(self):
        from guarddata import ledger

        self.reserve(0.6, provider="modal_personal", envelope="stage2-a")
        self.reserve(0.4, run_id="run-2", provider="modal_team", envelope="stage2-a")
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(0.01, run_id="run-3", provider="modal_team", envelope="stage2-a")
        self.assertIn("envelope stage2-a on modal_team", str(cm.exception))
        self.assertIn("cap 1.00", str(cm.exception))
        st = self.status()
        self.assertEqual(st["envelopes"]["stage2-a"]["providers"]["modal"],
                         {"cap": 1.0, "spent": 0.0, "reserved": 1.0, "left": 0.0})  # fmt: skip

    def test_an_account_outside_the_envelope_is_refused(self):
        from guarddata import ledger

        self.caps["providers"]["hf_jobs"] = {"cap_usd": 120, "note": "", "source": ""}
        with self.assertRaises(ledger.LedgerRefused) as cm:
            self.reserve(1.0, provider="hf_jobs", envelope="stage2-a")
        self.assertIn("no cap", str(cm.exception))


class LockTest(LedgerCase):
    @SKIP_NO_CAPS
    def test_two_processes_append_without_loss(self):
        ctx = multiprocessing.get_context("fork")
        procs = [ctx.Process(target=append_many, args=(self.path, 50)) for _ in range(2)]
        for p in procs:
            p.start()
        for p in procs:
            p.join()
        self.assertEqual([p.exitcode for p in procs], [0, 0])
        recs = rows_of(self.path)
        self.assertEqual(len(recs), 100)
        self.assertAlmostEqual(sum(r["usd"] for r in recs), 1.0, places=6)


class CliTest(LedgerCase):
    def argv(self, *args):
        return list(args)

    def run_cli(self, *args, ledger_path=None):
        from guarddata import ledger

        caps_path = self.dir / "caps.json"
        caps_path.write_text(json.dumps(self.caps))
        env = {"GUARD_LEDGER": str(ledger_path or self.path), "GUARD_CREDITS": str(caps_path)}
        with mock.patch.dict(os.environ, env, clear=True):
            return ledger.main(self.argv(*args))

    def test_reserve_status_and_exit_3_on_refusal(self):

        self.assertEqual(self.run_cli("reserve", "--provider", "nebius", "--run-id", "r1", "--est", "0.5"), 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli("status"), 0)
        text = out.getvalue()
        self.assertIn("nebius", text)
        self.assertIn("0.50", text)
        self.assertIn("envelope stage2-a", text)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_cli("reserve", "--provider", "nebius", "--run-id", "r2", "--est", "99"), 3)
        self.assertEqual(rows_of(self.path)[-1]["kind"], "refused")

    def test_settle_and_adjust_from_the_cli(self):
        self.run_cli("reserve", "--provider", "nebius", "--run-id", "r1", "--est", "1", "--envelope", "stage2-a")
        self.assertEqual(self.run_cli("settle", "--run-id", "r1", "--actual", "0.25"), 0)
        self.assertEqual(self.run_cli("adjust", "--provider", "mistral", "--usd", "1.27", "--note", "past"), 0)
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["reserve", "settle", "adjust"])
        self.assertEqual(recs[1]["usd"], 0.25)


class RunnerTest(LedgerCase):
    rows = [json.loads(x) for x in FIXTURE3.read_text().splitlines() if x.strip()]

    def env(self):
        return {"GUARD_LEDGER": str(self.path), "NEBIUS_API_KEY": "fake-test-value",
                "MISTRAL_API_KEY": "fake-test-value", "GIT_COMMIT": COMMIT}  # fmt: skip

    def run_live(self, call, roles=("teacher1",), caps_obj=None, variants=("bare",), rows=None, **kwargs):
        from guarddata.batch1 import run as run_mod

        cfg = json.loads(CONFIG.read_text())
        out = self.dir / "out"
        est_usd = kwargs.pop("est_usd", 0.5)
        env = self.env()
        if caps_obj is not None:
            caps_path = self.dir / "caps.json"
            caps_path.write_text(json.dumps(caps_obj))
            env["GUARD_CREDITS"] = str(caps_path)
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(io.StringIO()):
                run_mod.run_live(self.rows if rows is None else rows, list(variants), list(roles), cfg, str(GUIDE),
                                 out, thinking="on", call=call, envelope="stage2-a", est_usd=est_usd, **kwargs)  # fmt: skip
        return out

    @staticmethod
    def ok_call(prov, key, messages, max_tokens=None, extra=None):
        text = '{"verdict": "allow", "category": "none", "evidence": ""}'
        return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    @SKIP_NO_CAPS
    def test_the_runner_reserves_before_and_settles_after_the_live_call(self):
        out = self.run_live(self.ok_call)
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["reserve", "settle"])
        self.assertEqual(recs[0]["provider"], "nebius")
        self.assertEqual(recs[0]["envelope"], "stage2-a")
        self.assertEqual(recs[0]["usd"], 0.5)
        self.assertTrue(recs[0]["run_id"].startswith("out-teacher1-bare-on-"))
        self.assertEqual(recs[1]["run_id"], recs[0]["run_id"])
        self.assertAlmostEqual(recs[1]["usd"], 3 * 9e-6, places=6)
        self.assertEqual(len(rows_of(out / "teacher1-bare.jsonl")), 3)

    @SKIP_NO_CAPS
    def test_the_runner_settles_the_measured_cost_when_the_call_raises(self):
        calls = []

        def bad_call(prov, key, messages, max_tokens=None, extra=None):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("stub failure")
            return self.ok_call(prov, key, messages, max_tokens, extra)

        with self.assertRaises(RuntimeError):
            self.run_live(bad_call)
        recs = rows_of(self.path)
        self.assertEqual(recs[-1]["kind"], "settle")
        self.assertAlmostEqual(recs[-1]["usd"], 9e-6, places=6)  # one row done, not the whole estimate
        self.assertIn("before the run stopped", recs[-1]["note"])

    @SKIP_NO_CAPS
    def test_a_pass_stops_at_its_reserve_and_settles_the_measured_cost(self):
        from guarddata.batch1 import run as run_mod

        with self.assertRaises(run_mod.StopRun) as cm:
            self.run_live(self.ok_call, est_usd=0.000005)  # under one request's worst case: nothing is sent
        self.assertIn("reserve", str(cm.exception))
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["reserve", "settle"])
        self.assertEqual(recs[0]["usd"], 0.000005)
        self.assertEqual(recs[1]["usd"], 0.0)  # the measured cost (nothing sent), not the estimate
        self.assertEqual(len(rows_of(self.dir / "out" / "teacher1-bare.jsonl")), 0)

    def test_a_reserved_pass_that_never_starts_settles_zero(self):
        from guarddata.batch1 import run as run_mod

        caps_obj = caps({"nebius": 10.0, "mistral": 10.0}, {"stage2-a": {"nebius": 1.0, "mistral": 0.01}})
        with self.assertRaises(run_mod.StopRun) as cm:
            self.run_live(self.ok_call, roles=("teacher1", "teacher2"), caps_obj=caps_obj, est_usd=0.4)
        self.assertIn("envelope stage2-a on mistral", str(cm.exception))
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["reserve", "refused", "settle"])
        self.assertEqual(recs[0]["provider"], "nebius")
        self.assertEqual(recs[1]["provider"], "mistral")
        self.assertEqual(recs[2]["usd"], 0.0)
        self.assertIn("not started", recs[2]["note"])

    @SKIP_NO_CAPS
    def test_the_tiebreak_role_reserves_on_nebius(self):
        self.run_live(self.ok_call, roles=("tiebreak",))
        recs = rows_of(self.path)
        self.assertEqual(recs[0]["kind"], "reserve")
        self.assertEqual(recs[0]["provider"], "nebius")
        self.assertTrue(recs[0]["run_id"].startswith("out-tiebreak-bare-on-"))

    @SKIP_NO_CAPS
    def test_a_pass_that_fails_before_its_first_row_settles_zero(self):
        rows = [dict(self.rows[0])]
        rows[0]["id"] = 1  # not a string: the batch order breaks before the pool sends anything
        with self.assertRaises(AttributeError):
            self.run_live(self.ok_call, variants=("guide-batch16",), rows=rows)
        recs = rows_of(self.path)
        self.assertEqual([r["kind"] for r in recs], ["reserve", "settle"])
        self.assertEqual(recs[-1]["usd"], 0.0)
        self.assertIn("before its first row", recs[-1]["note"])

    def test_a_refused_reserve_stops_the_live_run_before_any_request(self):
        from guarddata.batch1 import run as run_mod

        caps_obj = caps({"nebius": 10.0}, {"stage2-a": {"nebius": 0.01}})
        calls = []

        def call(prov, key, messages, max_tokens=None, extra=None):
            calls.append(1)
            return self.ok_call(prov, key, messages, max_tokens, extra)

        with self.assertRaises(run_mod.StopRun) as cm:
            self.run_live(call, caps_obj=caps_obj)
        self.assertIn("envelope", str(cm.exception))
        self.assertEqual(calls, [])
        self.assertEqual(rows_of(self.path)[-1]["kind"], "refused")
        self.assertFalse(list((self.dir / "out").glob("*.jsonl")))

    def test_plan_and_dry_run_never_touch_the_ledger(self):
        from guarddata.batch1 import run as run_mod

        base = ["--sample", str(FIXTURE3), "--variants", "bare", "--roles", "teacher1",
                "--config", str(CONFIG), "--guide", str(GUIDE), "--out-dir", str(self.dir / "out")]  # fmt: skip
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_mod.main(base), 0)
                self.assertEqual(run_mod.main(base + ["--dry-run"]), 0)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
