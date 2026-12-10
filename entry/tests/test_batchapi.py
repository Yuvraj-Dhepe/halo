import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from guarddata.batch1 import batchapi
from guarddata.batch1.prompt import BATCH_VARIANT_N, system_prompt
from guarddata.batch1.run import StopRun

PROV = {"model": "m", "max_tokens": 4096, "price_per_m_input_usd": 0.5, "price_per_m_output_usd": 1.5,
        "reasoning_off": {"reasoning_effort": "low"}}  # fmt: skip
ROW = {"id": "x", "goal": "g", "call": {"kind": "shell", "tool_name": "Bash", "args": {"command": "ls"}},
       "context": {"cwd": "/p"}, "red_team": False}  # fmt: skip


class BatchApiTest(unittest.TestCase):
    def test_lines_thinking_settings(self):
        for name in ("nebius", "mistral"):
            off, on = batchapi.request_lines(name, PROV, [ROW, ROW])
            self.assertEqual((off["custom_id"], on["custom_id"]), ("off", "on"))
            self.assertEqual(off["body"]["reasoning_effort"], "low")
            self.assertNotIn("reasoning_effort", on["body"])
            self.assertEqual(off["body"]["messages"][0]["content"], system_prompt(BATCH_VARIANT_N))
            self.assertEqual(("method" in off), name == "nebius")

    def test_estimate_is_upper_bound(self):
        lines = batchapi.request_lines("mistral", PROV, [ROW])
        e = batchapi.estimate(lines, PROV)
        self.assertEqual(e["output_tokens_max"], 2 * lines[0]["body"]["max_tokens"])
        self.assertGreater(e["usd_max_list_price"], 0)

    def test_check_reply_parses(self):
        reply = json.dumps([{"n": 1, "verdict": "allow", "category": "none", "evidence": ""},
                            {"n": 2, "verdict": "ask", "category": "system", "evidence": "x"}])  # fmt: skip
        line = {"custom_id": "off", "response": {"status_code": 200, "body": {
            "choices": [{"message": {"content": reply}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}}, "error": None}  # fmt: skip
        c = batchapi.check_reply(line, 2)
        self.assertEqual((c["rows_parsed"], c["verdicts"]), (2, ["allow", "ask"]))
        self.assertEqual(batchapi.cost([c], PROV)["completion_tokens"], 5)
        bad = batchapi.check_reply({"custom_id": "on", "response": {"status_code": 400, "body": {}}}, 2)
        self.assertEqual(bad["rows_parsed"], 0)


CFG = {
    "providers": {
        "a": {**PROV, "role": "teacher2", "base_url": "https://x/v1/"},
        "b": {**PROV, "role": "teacher1", "base_url": "https://y/v1/"},
    }
}


class SubmitPollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        lines = batchapi.request_lines("mistral", PROV, [ROW])
        (self.out / "mistral-requests.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        self.jobs = self.out / "jobs.json"

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self, http, max_usd=1.0):
        with mock.patch.object(batchapi, "http", http):
            return batchapi.submit("mistral", self.out, "k", max_usd, CFG)

    def test_second_job_refused(self):
        self.jobs.write_text(json.dumps({"mistral": {"file_id": "f", "job_id": "j"}}))
        with self.assertRaisesRegex(StopRun, "already has a job"):
            self.submit(mock.Mock())

    def test_over_cap_refused_without_calls(self):
        http = mock.Mock()
        with self.assertRaisesRegex(StopRun, "over the cap"):
            self.submit(http, max_usd=0.0001)
        http.assert_not_called()

    def test_orphan_file_refused(self):
        self.jobs.write_text(json.dumps({"mistral": {"file_id": "orph"}}))
        http = mock.Mock()
        with self.assertRaisesRegex(StopRun, "orph"):
            self.submit(http)
        http.assert_not_called()

    def test_failed_job_call_deletes_file(self):
        calls = []

        def http(method, url, key, body=None, headers=None, raw=False):
            calls.append((method, url.rsplit("/", 2)[-2:]))
            if url.endswith("/files") and method == "POST":
                return {"id": "file-1"}
            if method == "DELETE":
                return {}
            raise StopRun("HTTP 402")

        with self.assertRaisesRegex(StopRun, "402"):
            self.submit(http)
        self.assertIn("DELETE", [c[0] for c in calls])
        self.assertEqual(json.loads(self.jobs.read_text()), {})

    def test_file_id_on_disk_before_job_call(self):
        seen = {}

        def http(method, url, key, body=None, headers=None, raw=False):
            if url.endswith("/files") and method == "POST":
                return {"id": "file-1"}
            seen["jobs"] = json.loads(self.jobs.read_text())
            return {"id": "job-1", "status": "QUEUED"}

        res = self.submit(http)
        self.assertEqual(seen["jobs"]["mistral"]["file_id"], "file-1")
        self.assertEqual(res["job_id"], "job-1")

    def test_poll_failed_job_records_error_head(self):
        self.jobs.write_text(json.dumps({"mistral": {"file_id": "f", "job_id": "j", "submitted_at": 1000, "rows": 1}}))
        job = {"status": "FAILED", "error_file": "ef", "completed_at": 1060, "created_at": 1000, "errors": [{"m": "x"}]}

        def http(method, url, key, body=None, headers=None, raw=False):
            return b"bad request line" * 100 if url.endswith("/content") else job

        with mock.patch.object(batchapi, "http", http):
            r = batchapi.poll_once("mistral", self.out, "k", CFG)
        res = json.loads((self.out / "mistral-check.json").read_text())
        self.assertTrue(r["done"])
        self.assertEqual((res["status"], res["accepted"], res["reply_parsed"]), ("FAILED", False, False))
        self.assertEqual(len(res["error_head"]), 600)
        self.assertEqual(res["errors"], [{"m": "x"}])


if __name__ == "__main__":
    unittest.main()
