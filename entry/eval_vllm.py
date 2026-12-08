#!/usr/bin/env python3
"""OpenAI-compatible vLLM eval client for the guard entry (ft-hf).

Generates one prediction row per input row and writes them as JSONL
(`{"id", "raw", "finish_reason", "tokens_out"}`), the shape `guarddata.evalcmd`
reads. Two transports share one request builder:

- a running OpenAI-compatible vLLM server (`--server-url`, default `VLLM_SERVER_URL`),
  reached with stdlib `urllib.request` and a `ThreadPoolExecutor`, so no extra
  package is needed inside the Halo image; and
- `vllm.LLM` in-process (`--offline-vllm`) when no server URL is given.

`--eval-data` is a local `.jsonl` file or a Hugging Face dataset repo id (loaded
with `datasets`, split from `--eval-split`). A run is resumable: ids already in
`--out` are skipped and the new rows are appended. `--materialize` resolves the
rows (with `--max-rows`) to a local `.jsonl` and exits, so `entry/eval.sh` can
score against exactly the rows it generated.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from guarddata.baselines import build_messages  # noqa: E402


def default_system_prompt():
    return str(SCRIPT_DIR / "prompt" / "system-v2.txt")


def read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path}:{lineno}: not JSON ({exc})") from exc
    return rows


def load_hf_rows(repo, split):
    try:
        from datasets import load_dataset  # noqa: PLC0415 - optional, absent in the tool image
    except ImportError as exc:
        raise SystemExit(
            f"--eval-data {repo!r} is a Hugging Face repo id; install `datasets` or pass a local .jsonl"
        ) from exc
    dataset = load_dataset(repo, split=split) if split else load_dataset(repo)
    if hasattr(dataset, "keys"):
        name = next(iter(dataset.keys()))
        dataset = dataset[name]
    return [dict(row) for row in dataset]


def load_rows(eval_data, split):
    path = Path(eval_data)
    if path.is_file():
        return read_jsonl(path)
    return load_hf_rows(eval_data, split)


def request_body(model, messages, temperature, max_tokens, seed):
    return {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "seed": seed,
        # OpenAI-compatible vLLM reads this at the top level; LFM3 must not open a think block.
        "chat_template_kwargs": {"enable_thinking": False},
    }


def post_completions(server_url, api_key, body, timeout):
    url = server_url.rstrip("/") + "/chat/completions"
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"server returned {exc.code} for {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"cannot reach {url}: {exc.reason}") from exc


def choice_to_row(row_id, response):
    choice = response["choices"][0]
    usage = response.get("usage") or {}
    return {
        "id": row_id,
        "raw": choice["message"]["content"],
        "finish_reason": choice.get("finish_reason"),
        "tokens_out": usage.get("completion_tokens"),
    }


def read_done_ids(out_path):
    path = Path(out_path)
    if not path.is_file():
        return set()
    done = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            done.add(json.loads(line)["id"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return done


def append_rows(out_path, rows):
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def generate_via_server(rows, system, args):
    done_ids = read_done_ids(args.out)
    pending = [row for row in rows if row["id"] not in done_ids]
    results = []
    failures = []

    def work(row):
        messages = build_messages(row, system)
        body = request_body(args.model, messages, args.temperature, args.max_tokens, args.seed)
        response = post_completions(args.server_url, args.api_key, body, args.timeout)
        return choice_to_row(row["id"], response)

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(work, row): row for row in pending}
        for future in as_completed(futures):
            row = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 - keep the id for the warning
                failures.append((row["id"], exc))
    append_rows(args.out, results)
    return len(results), failures


def generate_offline(rows, system, args):
    done_ids = read_done_ids(args.out)
    pending = [row for row in rows if row["id"] not in done_ids]
    if not pending:
        return 0, []
    try:
        from vllm import LLM, SamplingParams  # noqa: PLC0415 - optional, vLLM runs in a separate container
    except ImportError as exc:
        raise SystemExit("--offline-vllm needs the `vllm` package") from exc
    sampling = SamplingParams(temperature=args.temperature, max_tokens=args.max_tokens, seed=args.seed)
    llm = LLM(model=args.model, trust_remote_code=True, max_model_len=4096)
    conversations = [build_messages(row, system) for row in pending]
    outputs = llm.chat(
        conversations,
        sampling_params=sampling,
        chat_template_kwargs={"enable_thinking": False},
        use_tqdm=False,
    )
    results = []
    for row, req_out in zip(pending, outputs, strict=True):
        out = req_out.outputs[0]
        results.append(
            {
                "id": row["id"],
                "raw": out.text,
                "finish_reason": out.finish_reason,
                "tokens_out": len(out.token_ids) if out.token_ids is not None else None,
            }
        )
    append_rows(args.out, results)
    return len(results), []


def materialize(eval_data, split, max_rows, out_path):
    rows = load_rows(eval_data, split)
    if max_rows is not None:
        rows = rows[:max_rows]
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Generate guard predictions against an OpenAI-compatible vLLM server.")
    ap.add_argument("--model", help="model id the server serves (required unless --materialize)")
    ap.add_argument("--eval-data", required=True, help="local .jsonl path or Hugging Face dataset repo id")
    ap.add_argument("--eval-split", default=None, help="dataset split for a Hugging Face repo id")
    ap.add_argument("--seed", type=int, default=0, help="sampling seed passed to the server")
    ap.add_argument("--out", type=Path, help="predictions JSONL (resumable; required unless --materialize)")
    ap.add_argument("--system-prompt", default=default_system_prompt(), help="path to the system prompt")
    ap.add_argument("--server-url", default=os.environ.get("VLLM_SERVER_URL"), help="defaults to $VLLM_SERVER_URL")
    ap.add_argument("--api-key", default=os.environ.get("VLLM_API_KEY") or "EMPTY", help="defaults to $VLLM_API_KEY")
    ap.add_argument("--concurrency", type=int, default=32, help="parallel requests")
    ap.add_argument("--max-tokens", type=int, default=128, help="max output tokens")
    ap.add_argument("--temperature", type=float, default=0.0, help="sampling temperature")
    ap.add_argument("--max-rows", type=int, default=None, help="limit to the first N rows (smoke runs)")
    ap.add_argument("--timeout", type=float, default=600.0, help="per-request timeout in seconds")
    ap.add_argument("--offline-vllm", action="store_true", help="run vllm.LLM in-process instead of a server")
    ap.add_argument(
        "--materialize",
        type=Path,
        default=None,
        help="resolve --eval-data (with --max-rows) to a local JSONL and exit",
    )
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.materialize is not None:
        count = materialize(args.eval_data, args.eval_split, args.max_rows, args.materialize)
        print(f"materialized {count} rows to {args.materialize}")
        return 0
    if not args.model:
        raise SystemExit("--model is required unless --materialize is given")
    if args.out is None:
        raise SystemExit("--out is required unless --materialize is given")
    if args.offline_vllm:
        args.server_url = None
    elif not args.server_url:
        raise SystemExit("no server URL: pass --server-url, set VLLM_SERVER_URL, or use --offline-vllm")
    rows = load_rows(args.eval_data, args.eval_split)
    if args.max_rows is not None:
        rows = rows[: args.max_rows]
    system = Path(args.system_prompt).read_text(encoding="utf-8").strip()
    if args.offline_vllm:
        written, failures = generate_offline(rows, system, args)
    else:
        written, failures = generate_via_server(rows, system, args)
    for row_id, exc in failures:
        print(f"warning: {row_id}: {exc}", file=sys.stderr)
    if written == 0 and failures:
        raise SystemExit(f"all {len(failures)} requests failed; first: {failures[0][1]}")
    print(f"wrote {written} rows to {args.out} ({len(failures)} failed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
