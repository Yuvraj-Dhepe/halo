"""Batch API check: one batch job per provider, with the thinking settings of the hybrid pipeline.

    python -m guarddata.batch1.batchapi build  --rows ROWS --out-dir DIR
    python -m guarddata.batch1.batchapi submit --provider nebius|mistral --out-dir DIR --max-usd 0.05
    python -m guarddata.batch1.batchapi poll   --provider nebius|mistral --out-dir DIR [--wait SECONDS --every SECONDS]

`build` writes `<provider>-requests.jsonl`: line `off` is a batch request with thinking off (pass 1), line `on` is the
same rows with the provider's default thinking (the disagreement pass). Both use the real prompt builder.
`submit` uploads the file and creates the job (once per provider); it records the job id in `jobs.json`.
`poll` reads the job; when it is finished it downloads the output, parses every reply with `parse_batch_reply` and
writes `<provider>-check.json` (accepted, parsed, turnaround, cost). The job file holds ids and times, never keys.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from guarddata.batch1.prompt import build_batch_messages, parse_batch_reply
from guarddata.batch1.run import BATCH_MAX_TOKENS, StopRun, reply_text

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "configs" / "data" / "teachers.json"
ROLE = {"nebius": "teacher1", "mistral": "teacher2"}
SETTINGS = ("off", "on")  # custom_id of the two request lines
DONE = {
    "nebius": {"completed", "failed", "expired", "cancelled"},
    "mistral": {"SUCCESS", "FAILED", "TIMEOUT_EXCEEDED", "CANCELLED"},
}
CHARS_PER_TOKEN = 3.5
COMPLETION_WINDOW = "24h"


def provider_cfg(name, cfg=None):
    cfg = cfg or json.loads(CONFIG.read_text())
    return next(v for v in cfg["providers"].values() if v["role"] == ROLE[name])


def request_body(prov, rows, setting):
    """The chat body of one batch request: the pipeline's real body (see run.call_chat), thinking off adds the
    provider's `reasoning_off` fields, thinking on adds nothing."""
    extra = prov["reasoning_off"] if setting == "off" else {}
    return {
        "model": prov["model"],
        "messages": build_batch_messages(rows),
        "temperature": 0,
        "max_tokens": prov.get("batch_max_tokens", BATCH_MAX_TOKENS),
        **extra,
    }


def request_lines(name, prov, rows):
    out = []
    for setting in SETTINGS:
        body = request_body(prov, rows, setting)
        if name == "nebius":
            out.append({"custom_id": setting, "method": "POST", "url": "/v1/chat/completions", "body": body})
        else:
            out.append({"custom_id": setting, "body": body})
    return out


def estimate(lines, prov):
    """Upper bound in USD at list price: prompt tokens from characters, every reply at the max_tokens limit."""
    chars = sum(len(m["content"]) for ln in lines for m in ln["body"]["messages"])
    tin = int(chars / CHARS_PER_TOKEN)
    tout = sum(ln["body"]["max_tokens"] for ln in lines)
    usd = tin * prov["price_per_m_input_usd"] / 1e6 + tout * prov["price_per_m_output_usd"] / 1e6
    return {"input_tokens": tin, "output_tokens_max": tout, "usd_max_list_price": round(usd, 5)}


def load_rows(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


def build(rows_path, out_dir, cfg=None):
    rows = load_rows(rows_path)
    assert all(r.get("red_team") is False for r in rows), "check rows must be neutral (red_team false)"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    for name in ROLE:
        prov = provider_cfg(name, cfg)
        lines = request_lines(name, prov, rows)
        (out / f"{name}-requests.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines))
        report[name] = {"rows": len(rows), "requests": len(lines), **estimate(lines, prov)}
    return report


# ---- HTTP -----------------------------------------------------------------------------------------------------


def http(method, url, key, body=None, headers=None, raw=False):
    h = {"Authorization": f"Bearer {key}", "User-Agent": "guarddata-batchapi/1", **(headers or {})}
    data = None
    if isinstance(body, (bytes, bytearray)):
        data = bytes(body)
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = resp.read()
    except urllib.error.HTTPError as e:
        raise StopRun(f"{method} {url} -> HTTP {e.code}: {e.read()[:600].decode(errors='replace')}") from None
    return payload if raw else json.loads(payload)


def multipart(path, purpose):
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\n{purpose}\r\n'.encode(),
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{Path(path).name}"\r\n'
        "Content-Type: application/jsonl\r\n\r\n".encode(),
        Path(path).read_bytes(),
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def api_base(prov):
    return prov["base_url"].rstrip("/")


def submit(name, out_dir, key, max_usd, cfg=None):
    prov = provider_cfg(name, cfg)
    out = Path(out_dir)
    jobs_path = out / "jobs.json"
    jobs = json.loads(jobs_path.read_text()) if jobs_path.exists() else {}
    old = jobs.get(name)
    if old and not old.get("job_id"):
        raise StopRun(
            f"{name} has an uploaded file {old['file_id']} but no job. Delete it, then remove the entry from jobs.json: "
            f'curl -X DELETE -H "Authorization: Bearer $KEY" {api_base(prov)}/files/{old["file_id"]}'
        )
    if old:
        raise StopRun(f"{name} already has a job ({old['job_id']}); the check sends one request per provider")
    req_path = out / f"{name}-requests.jsonl"
    lines = [json.loads(x) for x in req_path.read_text().splitlines()]
    est = estimate(lines, prov)
    n_rows = len(json.loads(lines[0]["body"]["messages"][1]["content"])["rows"])
    if est["usd_max_list_price"] > max_usd:
        raise StopRun(f"estimate {est['usd_max_list_price']} USD is over the cap {max_usd} USD")
    base = api_base(prov)
    body, hdr = multipart(req_path, "batch")
    t0 = time.time()
    f = http("POST", f"{base}/files", key, body, hdr)
    jobs[name] = {"file_id": f["id"], "submitted_at": round(t0), "rows": n_rows, "estimate": est}
    jobs_path.write_text(json.dumps(jobs, indent=1) + "\n")  # the file id is on disk before the job call
    try:
        if name == "nebius":
            job = http("POST", f"{base}/batches", key, {"input_file_id": f["id"], "endpoint": "/v1/chat/completions",
                                                          "completion_window": COMPLETION_WINDOW})  # fmt: skip
        else:
            job = http("POST", f"{base}/batch/jobs", key, {"model": prov["model"], "input_files": [f["id"]],
                                                             "endpoint": "/v1/chat/completions", "metadata": {"job_type": "t9-check"}})  # fmt: skip
    except StopRun as e:
        try:
            http("DELETE", f"{base}/files/{f['id']}", key)
        except StopRun as d:
            raise StopRun(f"{e}; the uploaded file {f['id']} is still there (delete failed: {d})") from None
        del jobs[name]
        jobs_path.write_text(json.dumps(jobs, indent=1) + "\n")
        raise
    jobs[name].update({"job_id": job["id"], "status_at_submit": job.get("status")})
    jobs_path.write_text(json.dumps(jobs, indent=1) + "\n")
    return jobs[name]


def get_job(name, prov, key, job_id):
    base = api_base(prov)
    return http("GET", f"{base}/batches/{job_id}" if name == "nebius" else f"{base}/batch/jobs/{job_id}", key)


def result_lines(text):
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def check_reply(line, n_rows):
    """One output line -> {setting, status_code, usage, parsed_rows, finish_reason}. Parses with parse_batch_reply."""
    resp = line.get("response") or {}
    body = resp.get("body") or {}
    choice = (body.get("choices") or [{}])[0]
    text = reply_text(choice.get("message"))
    parsed = parse_batch_reply(text, n_rows)
    return {
        "setting": line.get("custom_id"),
        "status_code": resp.get("status_code"),
        "error": line.get("error"),
        "finish_reason": choice.get("finish_reason"),
        "usage": body.get("usage"),
        "rows_parsed": len(parsed),
        "rows_expected": n_rows,
        "verdicts": [parsed[i]["verdict"] for i in sorted(parsed)],
        "reply_head": text[:200],
    }


def cost(lines, prov):
    pt = sum(((x["usage"] or {}).get("prompt_tokens") or 0) for x in lines)
    ct = sum(((x["usage"] or {}).get("completion_tokens") or 0) for x in lines)
    return {"prompt_tokens": pt, "completion_tokens": ct,
            "usd_list_price": round(pt * prov["price_per_m_input_usd"] / 1e6 + ct * prov["price_per_m_output_usd"] / 1e6, 6)}  # fmt: skip


def poll_once(name, out_dir, key, cfg=None):
    """Read the job. When it is finished, download and parse the output and write `<name>-check.json`."""
    prov = provider_cfg(name, cfg)
    out = Path(out_dir)
    jobs = json.loads((out / "jobs.json").read_text())
    j = jobs[name]
    job = get_job(name, prov, key, j["job_id"])
    status = job.get("status")
    (out / f"{name}-job-last.json").write_text(json.dumps(job, indent=1) + "\n")
    if status not in DONE[name]:
        return {"provider": name, "job_id": j["job_id"], "status": status, "done": False}
    n_rows = j["rows"]
    if name == "nebius":
        fid = job.get("output_file_id")
        finished = job.get("completed_at") or job.get("finished_at")
        started = job.get("created_at")
    else:
        fid = job.get("output_file")
        finished = job.get("completed_at")
        started = job.get("created_at")
    efid = job.get("error_file_id") if name == "nebius" else job.get("error_file")
    error_head = None
    if efid:
        error_head = http("GET", f"{api_base(prov)}/files/{efid}/content", key, raw=True).decode(errors="replace")[:600]
    lines = []
    if fid:
        raw = http("GET", f"{api_base(prov)}/files/{fid}/content", key, raw=True).decode()
        (out / f"{name}-output.jsonl").write_text(raw)
        lines = result_lines(raw)
    checks = [check_reply(x, n_rows) for x in lines]
    res = {
        "provider": name,
        "model": prov["model"],
        "job_id": j["job_id"],
        "status": status,
        "accepted": status in ("completed", "SUCCESS") and bool(lines) and all(c["status_code"] == 200 for c in checks),
        "reply_parsed": bool(checks) and all(c["rows_parsed"] == c["rows_expected"] for c in checks),
        "turnaround_min_since_submit": round((finished - j["submitted_at"]) / 60, 1) if finished else None,
        "turnaround_min_provider_clock": round((finished - started) / 60, 1) if finished and started else None,
        "requests": checks,
        "cost": cost(checks, prov),
        "request_counts": job.get("request_counts"),
        "errors": job.get("errors"),
        "error_file": efid,
        "error_head": error_head,
    }
    (out / f"{name}-check.json").write_text(json.dumps(res, indent=1) + "\n")
    return {**res, "done": True}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("build", "submit", "poll"))
    ap.add_argument("--rows", default=str(ROOT / "data" / "processed" / "batch-api-check" / "rows.jsonl"))
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "processed" / "batch-api-check" / "results"))
    ap.add_argument("--provider", choices=tuple(ROLE))
    ap.add_argument("--max-usd", type=float, default=0.05)
    ap.add_argument("--wait", type=int, default=0, help="poll until done, for at most this many seconds")
    ap.add_argument("--every", type=int, default=180)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        print(json.dumps(build(args.rows, args.out_dir), indent=1))
        return 0
    prov = provider_cfg(args.provider)
    key = os.environ.get(prov["key_env"])
    if not key:
        print(f"{prov['key_env']} is not set", file=sys.stderr)
        return 2
    try:
        if args.cmd == "submit":
            print(json.dumps(submit(args.provider, args.out_dir, key, args.max_usd), indent=1))
            return 0
        deadline = time.time() + args.wait
        while True:
            r = poll_once(args.provider, args.out_dir, key)
            print(json.dumps({k: v for k, v in r.items() if k != "requests"}), flush=True)
            if r["done"] or time.time() + args.every > deadline:
                if r["done"]:
                    print(json.dumps(r["requests"], indent=1))
                return 0
            time.sleep(args.every)
    except StopRun as e:
        print(f"stopped: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
