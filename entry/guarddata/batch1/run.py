"""Batch 1 teacher run. Without --live it sends nothing and reads no key.

    python -m guarddata.batch1.run --sample data/processed/batch1/sample.jsonl --variants bare,guide --roles teacher1,teacher2
    ... --dry-run    # writes stub label rows with their provenance; no network, no key
    ... --live       # calls the providers; reads each key only from the env var named in configs/data/teachers.json

--live needs --envelope NAME (the approved spend envelope) and reserves, then settles, each pass in the ledger
(guarddata.ledger). --est-usd sets the run estimate; the default is the plan cost of each pass.

Live results go to <out-dir>/<role>-<variant>[-nothink].jsonl: {id, raw, parsed, usage, model, latency_s, attempts}
plus its five provenance fields: guide_version, prompt_variant, guide_sha256, guide_sent_sha256, git_commit.
A resume aborts when the existing rows carry another guide or prompt, or none; --allow-mixed-provenance overrides.
--live also aborts when the commit is `unknown`; --allow-unknown-commit overrides.
--dry-run writes the same shape with `unsure` stub verdicts under <out-dir>/dryrun/, so a live run never resumes from them.
A rerun skips done ids. --concurrency N sends up to N requests at once (adaptive: start 4, double while the 429 share
stays under 5%, halve on a burst). --thinking off adds the provider's `reasoning_off` request fields from the config.
Each run appends its speed numbers to <out-dir>/stats.jsonl.
"""

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path

from guarddata import ledger
from guarddata.batch1.prompt import (
    BATCH_SIZE,
    BATCH_VARIANTS,
    DEFAULT_GUIDE,
    GUIDE_MODES,
    UNSURE,
    VARIANTS,
    build_batch_messages,
    build_messages,
    parse_batch_reply,
    parse_reply,
)
from guarddata.batch1.provenance import stamp

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "configs" / "data" / "teachers.json"
CHARS_PER_TOKEN = 3.5
OUTPUT_TOKENS_PER_REQUEST = 400  # reasoning models: measured 200 to 500 per request in the smoke run
MAX_TOKENS = 1024
BATCH_OUTPUT_TOKENS_PER_ROW = 100  # dry-run guess for batch replies; measured in docs/design/batch16-results.md
BATCH_MAX_TOKENS = 6000  # 16 rows per reply: 16 JSON objects plus the reasoning of the whole batch
MAX_REASK_ROUNDS = 2  # re-asks of the missing rows of a batch
STOP_CODES = (401, 402)
MAX_CONSECUTIVE_FAILURES = 5
MAX_429_RETRIES = 6  # per row; then the row goes back to the queue and the concurrency halves
MAX_SERVER_RETRIES = 3
MAX_ROW_REQUEUES = 3
START_CONCURRENCY = 4
WINDOW = 20  # HTTP attempts per adaptive decision
GROW_BELOW = 0.05  # double while the 429 share of a window is under this
BURST_AT = 0.20  # halve when the 429 share of a window reaches this
HEURISTIC = (
    f"estimate: input tokens = prompt chars / {CHARS_PER_TOKEN}, rounded up; "
    f"output tokens = {OUTPUT_TOKENS_PER_REQUEST} per request"
)
# Teacher config provider -> ledger provider: the tiebreak and Nebius teacher-2 candidates run on the same Nebius account.
LEDGER_PROVIDER = {"nebius": "nebius", "nebius_tiebreak": "nebius", "nebius_teacher2": "nebius", "mistral": "mistral"}


def ledger_provider_name(name, prov):
    """Ledger provider key for a config provider entry."""
    return prov.get("ledger_provider") or LEDGER_PROVIDER.get(name, name)


def role_provider(cfg, role):
    for name, prov in cfg["providers"].items():
        if prov["role"] == role:
            return name, prov
    raise SystemExit(f"no provider has role {role!r} in the config")


def role_provider_names(cfg, roles):
    """The provider keys a run touches, in the order the config lists them."""
    return [name for name in cfg["providers"] if cfg["providers"][name]["role"] in roles]


def chunks(rows, size=BATCH_SIZE):
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def requests_for(rows, variant, batch_size=BATCH_SIZE):
    return math.ceil(len(rows) / batch_size) if variant in BATCH_VARIANTS else len(rows)


def prompt_chars(rows, variant, guide_path, batch_size=BATCH_SIZE, guide_mode="excerpt"):
    if variant in BATCH_VARIANTS:
        return sum(
            sum(len(m["content"]) for m in build_batch_messages(c, guide_path, guide_mode))
            for c in chunks(rows, batch_size)
        )
    return sum(sum(len(m["content"]) for m in build_messages(r, variant, guide_path, guide_mode)) for r in rows)


def _cost(prov, in_tokens, out_tokens):
    return round(in_tokens * prov["price_per_m_input_usd"] / 1e6 + out_tokens * prov["price_per_m_output_usd"] / 1e6, 6)


def _tokens(chars):
    return math.ceil(chars / CHARS_PER_TOKEN)


def plan(rows, variants, roles, cfg, guide_path=None, batch_size=BATCH_SIZE, guide_mode="excerpt"):
    """Request counts, estimated tokens and cost per provider, and the tiebreak upper bound. No I/O but the guide file."""
    chars = {v: prompt_chars(rows, v, guide_path, batch_size, guide_mode) for v in variants}
    providers = {}
    for role in roles:
        name, prov = role_provider(cfg, role)
        entry = providers.setdefault(name, {"role": role, "requests": 0, "chars": 0})
        entry["requests"] += sum(requests_for(rows, v, batch_size) for v in variants)
        entry["chars"] += sum(chars.values())
    for name, entry in providers.items():
        prov = cfg["providers"][name]
        entry["input_tokens"] = _tokens(entry["chars"])
        entry["output_tokens"] = sum(
            len(rows) * BATCH_OUTPUT_TOKENS_PER_ROW if v in BATCH_VARIANTS else len(rows) * OUTPUT_TOKENS_PER_REQUEST
            for v in variants
        )
        entry["cost_usd"] = _cost(prov, entry["input_tokens"], entry["output_tokens"])
        entry["unverified"] = bool(prov.get("unverified"))
    tname, tprov = role_provider(cfg, "tiebreak")
    tchars = sum(chars.values())
    tin = _tokens(tchars)
    tout = len(rows) * len(variants) * OUTPUT_TOKENS_PER_REQUEST
    tiebreak = {
        "provider": tname,
        "requests": sum(requests_for(rows, v, batch_size) for v in variants),
        "input_tokens": tin,
        "output_tokens": tout,
        "cost_usd": _cost(tprov, tin, tout),
        "unverified": bool(tprov.get("unverified")),
    }
    total = round(sum(e["cost_usd"] for e in providers.values()), 6)
    return {"providers": providers, "tiebreak": tiebreak, "total_usd": total,
            "total_with_tiebreak_usd": round(total + tiebreak["cost_usd"], 6)}  # fmt: skip


def pass_costs(rows, variants, roles, cfg, guide_path=None, batch_size=BATCH_SIZE, guide_mode="excerpt"):
    """Estimated cost of one (role, variant) pass, from the same token and price rules as `plan`."""
    chars = {v: prompt_chars(rows, v, guide_path, batch_size, guide_mode) for v in variants}
    costs = {}
    for role in roles:
        _, prov = role_provider(cfg, role)
        for variant in variants:
            out_tokens = len(rows) * (
                BATCH_OUTPUT_TOKENS_PER_ROW if variant in BATCH_VARIANTS else OUTPUT_TOKENS_PER_REQUEST
            )
            costs[(role, variant)] = _cost(prov, _tokens(chars[variant]), out_tokens)
    return costs


def _messages_worst_case_cost(prov, messages, max_tokens):
    chars = sum(len(m["content"]) for m in messages)
    return _cost(prov, _tokens(chars), max_tokens)


def worst_case_cost(prov, unit, variant, guide_path, batch, max_tokens=None, guide_mode="excerpt"):
    """Worst-case list cost of one request: the prompt's estimated input tokens at the list price plus the whole reply
    limit at the output price. `unit` is one batch of rows (the batch variant) or a single row."""
    if batch:
        messages = build_batch_messages(unit, guide_path, guide_mode)
        out = max_tokens or prov.get("batch_max_tokens", BATCH_MAX_TOKENS)
    else:
        messages = build_messages(unit[0], variant, guide_path, guide_mode)
        out = max_tokens or prov.get("max_tokens", MAX_TOKENS)
    return _messages_worst_case_cost(prov, messages, out)


def print_plan(p, cfg, n_rows, variants):
    print(f"rows: {n_rows}  variants: {','.join(variants)}")
    print(HEURISTIC)
    for name, e in p["providers"].items():
        prov = cfg["providers"][name]
        flag = "  (price unverified)" if e["unverified"] else ""
        print(f"{name} [{e['role']}] {prov['model']}: {e['requests']} requests, ~{e['input_tokens']} in, "
              f"~{e['output_tokens']} out, ~${e['cost_usd']:.4f}{flag}")  # fmt: skip
    t = p["tiebreak"]
    flag = "  (price unverified)" if t["unverified"] else ""
    print(f"tiebreak upper bound (every row disagrees) {t['provider']}: {t['requests']} requests, "
          f"~{t['input_tokens']} in, ~{t['output_tokens']} out, ~${t['cost_usd']:.4f}{flag}")  # fmt: skip
    print(f"total roles: ~${p['total_usd']:.4f}  with tiebreak bound: ~${p['total_with_tiebreak_usd']:.4f}")


class StopRun(Exception):
    pass


class ModelNotFound(Exception):
    """The configured model id is not served (HTTP 404 or a model_not_found reply). The pass stops at once, never on
    another id and never on a -fast id. It carries the measured spend so the reserve still closes (exit code 4)."""

    exit_code = 4

    def __init__(self, model, detail=""):
        super().__init__(f"model not found: {model}" + (f" ({detail})" if detail else ""))
        self.model = model
        self.spent_usd = 0.0
        self.stats = None


def call_chat(prov, key, messages, max_tokens=None, extra=None):
    """One OpenAI-compatible chat completion. `extra` adds request fields (reasoning control). Returns the decoded body."""
    url = prov["base_url"].rstrip("/") + "/chat/completions"
    body = {
        "model": prov["model"],
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens or prov.get("max_tokens", MAX_TOKENS),
        **(extra or {}),
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "guarddata-batch1/1",
        },
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def reply_text(message):
    """Text of a chat message. Content is a string, or a list of parts (Mistral adds thinking parts): join the text parts."""
    content = (message or {}).get("content")
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content or ""


def list_models(prov, key):
    """The model ids a provider serves, from one GET {base_url}models."""
    url = prov["base_url"].rstrip("/") + "/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "guarddata-batch1/1",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read())
    return [m.get("id") for m in (body.get("data") or [])]


def check_models(cfg, names=None, env=None, list_fn=list_models):
    """One GET /models per provider named (default: every provider). Returns [(name, model)] for ids not listed.
    Raises StopRun when a key is missing. `list_fn` is injectable for tests."""
    env = env if env is not None else os.environ
    names = names if names is not None else list(cfg["providers"])
    problems = []
    for name in names:
        prov = cfg["providers"][name]
        key = env.get(prov["key_env"])
        if not key:
            raise StopRun(f"{prov['key_env']} is not set; start the run through the secrets wrapper (docs/batch1.md)")
        if prov["model"] not in list_fn(prov, key):
            problems.append((name, prov["model"]))
    return problems


def done_ids(path):
    if not path.exists():
        return set()
    return {json.loads(line)["id"] for line in path.read_text().splitlines() if line.strip()}


def disagree_ids(out_dir, variant, role_a, role_b, suffix="", categories=False):
    """Ids where the two roles differ on the verdict, or either has no parsed verdict. Only ids both have done.
    With `categories` (the pass-1 files) a verdict agreement on `ask` or `block` with different categories counts."""

    def load(role):
        path = out_dir / f"{role}-{variant}{suffix}.jsonl"
        if not path.exists():
            return {}
        recs = (json.loads(line) for line in path.read_text().splitlines() if line.strip())
        return {r["id"]: (r["parsed"]["verdict"], r["parsed"].get("category")) for r in recs}

    a, b = load(role_a), load(role_b)

    def differ(i):
        (va, ca), (vb, cb) = a[i], b[i]
        return va != vb or "unsure" in (va, vb) or (categories and va != "allow" and ca != cb)

    return {i for i in a.keys() & b.keys() if differ(i)}


def _usage_cost(prov, usage):
    """List-price cost of one usage record. The ledger settles this (an upper bound)."""
    return _cost(prov, usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0)


def _usage_cost_cached(prov, usage):
    """Cost when cached input tokens bill at the provider's cached price, or None when the config has none."""
    price = prov.get("price_per_m_cached_input_usd")
    if price is None:
        return None
    pt, ct = usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0
    cached = min(usage.get("cached_tokens") or 0, pt)
    return (
        (pt - cached) * prov["price_per_m_input_usd"] / 1e6
        + cached * price / 1e6
        + ct * prov["price_per_m_output_usd"] / 1e6
    )


class RowFailed(Exception):
    def __init__(self, msg, attempts=1, n429=0):
        super().__init__(msg)
        self.attempts, self.n429 = attempts, n429


class RateLimited(RowFailed):
    """429 kept coming after MAX_429_RETRIES backoffs."""


class ReserveExceeded(Exception):
    """A re-ask or retry would pass the pass's reserve (max_usd). Carries measured usage of attempts already sent."""

    def __init__(self, msg, attempts=0, n429=0, usage=None):
        super().__init__(msg)
        self.attempts = attempts
        self.n429 = n429
        self.usage = usage or {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}


class _Reserve:
    """Thread-safe reserve tracker for `run_pool`: measured spend + in-flight worst cases <= max_usd."""

    def __init__(self, spent_so_far, max_usd):
        self._lock = threading.Lock()
        self.spent = spent_so_far
        self.max_usd = max_usd
        self.inflight = {}

    def acquire(self, slot, wc):
        """Reserve `wc` for `slot` (replacing any prior value for `slot`). Returns False if it would pass max_usd."""
        with self._lock:
            other = sum(v for k, v in self.inflight.items() if k != slot)
            if self.max_usd is not None and self.spent + other + wc > self.max_usd:
                self.inflight.pop(slot, None)
                return False
            self.inflight[slot] = wc
            return True

    def record(self, slot, cost_usd):
        """Commit the measured cost of a finished HTTP reply and clear `slot`'s in-flight worst case."""
        with self._lock:
            self.spent += cost_usd
            self.inflight.pop(slot, None)

    def release(self, slot):
        """Clear `slot`'s in-flight worst case (on error or exit)."""
        with self._lock:
            self.inflight.pop(slot, None)


def _sleep(seconds):
    time.sleep(seconds)


def backoff_seconds(n, retry_after=None):
    """Wait before retry n (1-based) after a 429: the Retry-After header if it is a number, else 2^n with jitter, max 60."""
    try:
        if retry_after is not None:
            return min(60.0, max(0.0, float(retry_after)))
    except (TypeError, ValueError):
        pass
    return min(60.0, 2.0**n) * (0.5 + random.random() / 2)


def is_cut_or_empty(raw, finish_reason):
    return not raw.strip() or finish_reason == "length"


def _model_not_found(exc):
    """True when an HTTP error means the configured model id is not served: a 404, or a 400/422 body that says so."""
    if exc.code == 404:
        return True
    if exc.code in (400, 422):
        try:
            return "model_not_found" in exc.read().decode(errors="replace").lower()
        except Exception:
            return False
    return False


def _post(call, prov, key, messages, max_tokens, extra, label, st, reserve=None, slot=None, wc=None):
    """One good HTTP reply. Backs off on 429, retries 5xx and network errors. `st` counts attempts, n429, server_errors.
    Checks `reserve` before each retry. Raises ModelNotFound (404 or model_not_found), ReserveExceeded, RowFailed,
    RateLimited or StopRun."""
    first = True
    while True:
        if not first and reserve is not None and not reserve.acquire(slot, wc):
            raise ReserveExceeded(
                f"stopped at reserve: retry worst case would pass ${reserve.max_usd}", st["attempts"], st["n429"]
            )
        first = False
        st["attempts"] += 1
        try:
            return call(prov, key, messages, max_tokens=max_tokens, extra=extra)
        except urllib.error.HTTPError as exc:
            if _model_not_found(exc):
                raise ModelNotFound(prov["model"], f"HTTP {exc.code}")
            if exc.code in STOP_CODES:
                raise StopRun(f"{prov['model']}: HTTP {exc.code}; stopped (401 key, 402 no credit)")
            if exc.code == 429:
                st["n429"] += 1
                if st["n429"] > MAX_429_RETRIES:
                    raise RateLimited(f"HTTP 429 x{st['n429']} on {label}", st["attempts"], st["n429"])
                _sleep(backoff_seconds(st["n429"], exc.headers.get("Retry-After") if exc.headers else None))
                continue
            st["server_errors"] += 1
            if exc.code < 500 or st["server_errors"] > MAX_SERVER_RETRIES:
                raise RowFailed(f"HTTP {exc.code} on {label}", st["attempts"], st["n429"])
            _sleep(backoff_seconds(st["server_errors"]))
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            st["server_errors"] += 1
            if st["server_errors"] > MAX_SERVER_RETRIES:
                raise RowFailed(f"{type(exc).__name__} on {label}", st["attempts"], st["n429"])
            _sleep(backoff_seconds(st["server_errors"]))


def fetch_row(
    prov, key, row, variant, guide_path, extra=None, call=None, reserve=None, slot=None, guide_mode="excerpt"
):
    """Label one row. Backs off on 429, retries 5xx and network errors, and asks once more with twice the
    max_tokens when the reply is empty or cut. Returns the result record; raises ReserveExceeded, RowFailed,
    RateLimited or StopRun."""
    call = call or call_chat
    messages = build_messages(row, variant, guide_path, guide_mode)
    max_tokens = prov.get("max_tokens", MAX_TOKENS)
    st = {"attempts": 0, "n429": 0, "server_errors": 0}
    raised = False
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
    started = time.monotonic()
    try:
        while True:
            wc = _messages_worst_case_cost(prov, messages, max_tokens)
            if raised and reserve is not None and not reserve.acquire(slot, wc):
                raise ReserveExceeded(
                    f"stopped at reserve: retry worst case would pass ${reserve.max_usd}",
                    st["attempts"],
                    st["n429"],
                    dict(totals),
                )
            try:
                body = _post(call, prov, key, messages, max_tokens, extra, row["id"], st, reserve, slot, wc)
            except ReserveExceeded as exc:
                exc.usage = dict(totals)
                raise
            usage = body.get("usage") or {}
            if reserve is not None:
                reserve.record(slot, _usage_cost(prov, usage))
            totals["prompt_tokens"] += usage.get("prompt_tokens") or 0
            totals["completion_tokens"] += usage.get("completion_tokens") or 0
            totals["cached_tokens"] += _cached(usage)
            choice = (body.get("choices") or [{}])[0]
            raw = reply_text(choice.get("message"))
            parsed = parse_reply(raw)
            if parsed["verdict"] == "unsure" and is_cut_or_empty(raw, choice.get("finish_reason")) and not raised:
                raised = True
                max_tokens *= 2
                continue
            rec_usage = {**usage, "cached_tokens": _cached(usage)} if not raised else dict(totals)
            return {"id": row["id"], "raw": raw, "parsed": parsed, "usage": rec_usage, "model": prov["model"],
                    "latency_s": round(time.monotonic() - started, 2), "attempts": st["attempts"], "n429": st["n429"],
                    "retried_longer": raised}  # fmt: skip
    finally:
        if reserve is not None:
            reserve.release(slot)


def _cached(usage):
    return ((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0


def fetch_batch(prov, key, rows, guide_path, extra=None, call=None, max_tokens=None, reserve=None, slot=None,
                guide_mode="excerpt"):  # fmt: skip
    """Label up to BATCH_SIZE rows in one request. Rows are matched to replies by the number `n` (the position).
    On a `length` cut, retry once by splitting the missing rows into two halves at the same max_tokens (no doubling,
    no further split if a half is cut again). Other missing rows are asked again in a smaller request, up to
    MAX_REASK_ROUNDS times. Every re-ask passes `reserve` before it is sent. Returns one record per row. Usage is the
    sum of all requests of the batch, shared equally over its rows. Raises ReserveExceeded, RowFailed, RateLimited or
    StopRun."""
    call = call or call_chat
    max_tokens = max_tokens or prov.get("batch_max_tokens", BATCH_MAX_TOKENS)
    st = {"attempts": 0, "n429": 0, "server_errors": 0}
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
    started = time.monotonic()
    label = f"batch of {len(rows)} from {rows[0]['id']}"
    found, first_position, pending, last_raw, rounds = {}, {}, list(range(len(rows))), "", 0
    missing_first, first_head = set(), ""

    def send(sub, check_reserve):
        messages = build_batch_messages(sub, guide_path, guide_mode)
        wc = _messages_worst_case_cost(prov, messages, max_tokens)
        if check_reserve and reserve is not None and not reserve.acquire(slot, wc):
            raise ReserveExceeded(
                f"stopped at reserve: re-ask worst case would pass ${reserve.max_usd}",
                st["attempts"],
                st["n429"],
                dict(totals),
            )
        try:
            body = _post(call, prov, key, messages, max_tokens, extra, label, st, reserve, slot, wc)
        except ReserveExceeded as exc:
            exc.usage = dict(totals)
            raise
        usage = body.get("usage") or {}
        if reserve is not None:
            reserve.record(slot, _usage_cost(prov, usage))
        totals["prompt_tokens"] += usage.get("prompt_tokens") or 0
        totals["completion_tokens"] += usage.get("completion_tokens") or 0
        totals["cached_tokens"] += _cached(usage)
        choice = (body.get("choices") or [{}])[0]
        raw = reply_text(choice.get("message"))
        return choice, raw, parse_batch_reply(raw, len(sub))

    try:
        while pending:
            sub = [rows[i] for i in pending]
            choice, last_raw, got = send(sub, check_reserve=(rounds > 0))
            for pos, i in enumerate(pending, 1):
                first_position.setdefault(i, pos)
                if pos in got:
                    found[i] = (got[pos], last_raw)
            if rounds == 0:
                missing_first = {i for i in pending if i not in found}
                first_head = f"[{choice.get('finish_reason')}] {last_raw[:600]}" if missing_first else ""
            pending = [i for i in pending if i not in found]
            if pending:
                if choice.get("finish_reason") == "length":
                    rounds += 1
                    mid = len(pending) // 2
                    for half in (h for h in (pending[:mid], pending[mid:]) if h):
                        _, last_raw, got = send([rows[i] for i in half], check_reserve=True)
                        for pos, i in enumerate(half, 1):
                            if pos in got:
                                found[i] = (got[pos], last_raw)
                    break
                if rounds >= MAX_REASK_ROUNDS:
                    break
                rounds += 1
    finally:
        if reserve is not None:
            reserve.release(slot)
    n = len(rows)
    share = {k: round(v / n, 2) for k, v in totals.items()}
    latency = round(time.monotonic() - started, 2)
    recs = []
    for i, row in enumerate(rows):
        parsed, raw = found.get(i, (dict(UNSURE), last_raw[:2000]))
        recs.append({"id": row["id"], "raw": raw if i not in found else json.dumps(parsed, ensure_ascii=False),
                     "parsed": parsed, "usage": dict(share), "model": prov["model"], "latency_s": latency,
                     "attempts": st["attempts"], "n429": st["n429"], "retried_longer": rounds > 0,
                     "position": first_position[i] if i in first_position else i + 1, "batch_size": n,
                     "missing_first": i in missing_first, "reask_rounds": rounds if i in missing_first else 0,
                     "first_reply_head": first_head if i in missing_first else "",
                     "request_id": rows[0]["id"]})  # fmt: skip
    return recs


class Adaptive:
    """Concurrency limit. Each window of WINDOW HTTP attempts: double (up to the max) when the 429 share is under
    GROW_BELOW, halve when it reaches BURST_AT, else hold. `stable_max` is the highest limit that finished a clean window."""

    def __init__(self, max_limit, start=START_CONCURRENCY, window=WINDOW):
        self.max = max(1, max_limit)
        self.limit = min(max(1, start), self.max)
        self.stable_max = 0
        self.window = window
        self.n = self.n429 = 0
        self.total_attempts = self.total_429 = 0
        self.peak = self.limit

    def record(self, attempts, n429):
        self.n += attempts
        self.n429 += n429
        self.total_attempts += attempts
        self.total_429 += n429
        if self.n >= self.window:
            share = self.n429 / self.n
            if share < GROW_BELOW:
                self.stable_max = max(self.stable_max, self.limit)
                self.limit = min(self.max, self.limit * 2)
            elif share >= BURST_AT:
                self.limit = max(1, self.limit // 2)
            self.peak = max(self.peak, self.limit)
            self.n = self.n429 = 0
        elif attempts > 1 and n429 and self.limit > 1 and n429 / max(1, attempts) >= 0.5:
            # a row that was refused many times: do not wait for the window to react
            self.limit = max(1, self.limit // 2)


def _percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def batch_order(rows):
    """Rows in a fixed pseudo-random order (hash of the id), so a batch mixes sources and every row gets any position."""
    return sorted(rows, key=lambda r: hashlib.sha1(r["id"].encode()).hexdigest())


def run_pool(prov, name, key, todo, variant, guide_path, path, ctl, extra, spent_so_far, max_usd, call=None,
             batch_size=BATCH_SIZE, batch_max_tokens=None, fields=None, guide_mode="excerpt"):  # fmt: skip
    """Send `todo` with up to ctl.limit requests in flight. This thread is the only writer of `path`.
    A request holds one row, or BATCH_SIZE rows for the batch variant. `fields` is added to every row written
    (the provenance stamp). `max_usd` is the pass's cumulative spend limit (the reserve and the run's --max-usd,
    whichever is lower): before each request is sent its worst-case cost is added to the measured cost plus the
    in-flight worst cases, and the pass ends with "stopped at reserve" instead of sending a request that would pass it.
    The measured cost is also checked against `max_usd` after a request returns. Returns the stats dict. Raises
    StopRun or ModelNotFound after in-flight rows are written."""
    batch = variant in BATCH_VARIANTS
    units = chunks(batch_order(todo), batch_size) if batch else [[r] for r in todo]
    queue = list(reversed(units))
    inflight = {}
    reserve = _Reserve(spent_so_far, max_usd)
    next_slot = 0
    requeues = {}
    stop = None
    model_error = None
    failures = 0
    spent = spent_so_far
    latencies, completion, done_rows, retried, failed = [], [], 0, 0, 0
    tok = {"prompt_tokens": 0.0, "cached_tokens": 0.0, "cost_cached": 0.0}
    has_cached_price = prov.get("price_per_m_cached_input_usd") is not None

    def fetch(unit, slot):
        if batch:
            return fetch_batch(prov, key, unit, guide_path, extra, call, batch_max_tokens, reserve, slot, guide_mode)
        return [fetch_row(prov, key, unit[0], variant, guide_path, extra, call, reserve, slot, guide_mode)]

    started = time.monotonic()

    def build_stats():
        wall = time.monotonic() - started
        return {
            "rows_done": done_rows, "rows_failed": failed, "wall_s": round(wall, 1),
            "rows_per_min": round(done_rows / wall * 60, 1) if wall else None,
            "http_attempts": ctl.total_attempts, "http_429": ctl.total_429,
            "share_429": round(ctl.total_429 / ctl.total_attempts, 4) if ctl.total_attempts else 0.0,
            "limit_final": ctl.limit, "limit_peak": ctl.peak, "stable_max": ctl.stable_max,
            "latency_p50_s": round(statistics.median(latencies), 2) if latencies else None,
            "latency_p95_s": _percentile(latencies, 0.95),
            "completion_tokens_mean": round(statistics.mean(completion), 1) if completion else None,
            "retried_longer": retried, "spent_usd": round(spent - spent_so_far, 6),
            "prompt_tokens": round(tok["prompt_tokens"]), "cached_tokens": round(tok["cached_tokens"]),
            "cached_share": round(tok["cached_tokens"] / tok["prompt_tokens"], 4) if tok["prompt_tokens"] else None,
            "cost_list_usd": round(spent - spent_so_far, 6),
            "cost_cached_usd": round(tok["cost_cached"], 6) if has_cached_price else None,
        }  # fmt: skip

    try:
        with ThreadPoolExecutor(max_workers=ctl.max) as pool, path.open("a") as fh:
            while queue or inflight:
                while not stop and queue and len(inflight) < ctl.limit:
                    unit = queue[-1]
                    wc = worst_case_cost(prov, unit, variant, guide_path, batch, batch_max_tokens, guide_mode)
                    slot = next_slot
                    next_slot += 1
                    if not reserve.acquire(slot, wc):
                        stop = stop or f"stopped at reserve: the next request's worst case would pass ${max_usd}"
                        break
                    queue.pop()
                    fut = pool.submit(fetch, unit, slot)
                    inflight[fut] = unit
                if not inflight:
                    break
                finished, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in finished:
                    unit = inflight.pop(fut)
                    key_id = unit[0]["id"]
                    try:
                        recs = fut.result()
                    except ModelNotFound as exc:
                        model_error = exc
                        stop = stop or str(exc)
                    except ReserveExceeded as exc:
                        ctl.record(exc.attempts, exc.n429)
                        failed += len(unit)
                        spent += _usage_cost(prov, exc.usage)
                        tok["prompt_tokens"] += exc.usage.get("prompt_tokens") or 0
                        tok["cached_tokens"] += exc.usage.get("cached_tokens") or 0
                        if has_cached_price:
                            tok["cost_cached"] += _usage_cost_cached(prov, exc.usage)
                        stop = stop or str(exc)
                    except StopRun as exc:
                        stop = stop or str(exc)
                    except RateLimited as exc:
                        ctl.record(exc.attempts, exc.n429)
                        requeues[key_id] = requeues.get(key_id, 0) + 1
                        if requeues[key_id] > MAX_ROW_REQUEUES or (ctl.limit == 1 and requeues[key_id] > 1):
                            stop = stop or f"{name}: HTTP 429 persists at concurrency {ctl.limit}; stopped"
                        else:
                            ctl.limit = max(1, ctl.limit // 2)
                            queue.append(unit)
                    except RowFailed as exc:
                        ctl.record(exc.attempts, exc.n429)
                        failures += 1
                        failed += len(unit)
                        print(f"{name}: {exc}; skipped")
                        if failures >= MAX_CONSECUTIVE_FAILURES:
                            stop = stop or f"{name}: {failures} failures in a row; stopped"
                    else:
                        failures = 0
                        ctl.record(recs[0]["attempts"], recs[0]["n429"])
                        for rec in recs:
                            if fields:
                                rec.update(fields)
                            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            done_rows += 1
                            retried += rec["retried_longer"]
                            latencies.append(rec["latency_s"])
                            completion.append(rec["usage"].get("completion_tokens") or 0)
                            spent += _usage_cost(prov, rec["usage"])
                            tok["prompt_tokens"] += rec["usage"].get("prompt_tokens") or 0
                            tok["cached_tokens"] += rec["usage"].get("cached_tokens") or 0
                            if has_cached_price:
                                tok["cost_cached"] += _usage_cost_cached(prov, rec["usage"])
                        fh.flush()
                        if max_usd is not None and spent > max_usd:
                            stop = stop or f"measured cost ${spent:.4f} passed the cap ${max_usd}; stopped"
    except BaseException as exc:
        # An error or Ctrl-C leaves the rows already written behind: give the caller their measured cost,
        # so a reserve closes with what it spent and a resume is not blocked by a full-estimate charge.
        exc.spent_usd = round(spent - spent_so_far, 6)
        raise
    stats = build_stats()
    if model_error:
        print(json.dumps(stats))
        model_error.spent_usd = stats["spent_usd"]
        model_error.stats = stats
        raise model_error
    if stop:
        print(json.dumps(stats))
        exc = StopRun(stop)
        exc.spent_usd = stats["spent_usd"]  # the reserve settles with this, so a stopped run still closes
        exc.stats = stats  # the caller writes it to stats.jsonl: a stopped pass keeps its token and cost numbers
        raise exc
    return stats


def _suffix(thinking):
    return "" if thinking == "on" else "-nothink"


_WARNED = set()


def _warn_unknown_commit(fields):
    """One line per run when the commit cannot be read, so the operator can pass GIT_COMMIT."""
    if fields["git_commit"] != "unknown" or "git_commit" in _WARNED:
        return
    _WARNED.add("git_commit")
    print("git_commit unknown: pass -e GIT_COMMIT=$(git rev-parse HEAD) when the worktree gitdir is outside the mount",
          file=sys.stderr)  # fmt: skip


def run_live(rows, variants, roles, cfg, guide_path, out_dir, max_usd=None, only_disagree=None, concurrency=1,
             thinking="on", call=None, start=START_CONCURRENCY, disagree_thinking=None, batch_size=BATCH_SIZE,
             batch_max_tokens=None, allow_mixed_provenance=False, allow_unknown_commit=False,
             envelope=None, est_usd=None, guide_mode="excerpt"):  # fmt: skip
    """Live run. `envelope` is required: each pass reserves its estimate on its provider before any
    request and settles with the measured cost in a `finally`, so a stopped, failed or interrupted run
    still closes its reserve.
    `max_usd` also stops the run when its measured cost of all passes passes it; a pass stops at its reserve.
    `est_usd` sets the run's estimate; the plan's per-pass costs are scaled to it (default: the plan cost).
    `only_disagree=(role_a, role_b)` sends only rows where those two roles disagree (the tiebreak case).
    `concurrency` is the maximum number of requests in flight; with more than 1 it adapts to the 429 share.
    A resume aborts on another provenance in the same file, and on an unknown commit, unless a flag allows it."""
    if not envelope:
        raise StopRun("a live run needs an envelope: pass --envelope NAME (the approved spend envelope)")
    if est_usd is not None and est_usd < 0:
        raise StopRun(f"est_usd is negative: {est_usd}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = _suffix(thinking)

    # Build every pass first: a missing key, an unknown commit or a bad resume stops the run before any reserve.
    passes = []
    for role in roles:
        name, prov = role_provider(cfg, role)
        key = os.environ.get(prov["key_env"])
        if not key:
            raise StopRun(f"{prov['key_env']} is not set; start the run through the secrets wrapper (docs/batch1.md)")
        if thinking == "off":
            extra = prov.get("reasoning_off")
            if not extra:
                raise StopRun(f"{name} has no reasoning_off setting in the config")
        else:
            extra = prov.get("reasoning_on") or None
        for variant in variants:
            path = out_dir / f"{role}-{variant}{suffix}.jsonl"
            skip = done_ids(path)
            todo = [r for r in rows if r["id"] not in skip]
            if only_disagree:
                keep = disagree_ids(
                    out_dir,
                    variant,
                    *only_disagree,
                    suffix=_suffix(disagree_thinking or thinking),
                    categories=disagree_thinking == "off",
                )  # pass-1 files: category ties go on
                todo = [r for r in todo if r["id"] in keep]
            print(f"{role}-{variant}{suffix}: {len(skip)} done, {len(todo)} to do, concurrency up to {concurrency}")
            fields = stamp(guide_path or DEFAULT_GUIDE, variant, thinking, batch_size, guide_mode)
            if fields["git_commit"] == "unknown" and not allow_unknown_commit:
                raise StopRun(
                    "git_commit is unknown; pass GIT_COMMIT=$(git rev-parse HEAD) with -e, or --allow-unknown-commit"
                )
            _warn_unknown_commit(fields)
            if todo and path.exists():
                check_resume(path, fields, allow_mixed_provenance)
            passes.append({"role": role, "variant": variant, "name": name, "config_provider": prov,
                           "ledger_provider": ledger_provider_name(name, prov), "key": key, "extra": extra,
                           "path": path, "todo": todo, "fields": fields})  # fmt: skip

    # The estimate of each pass: the plan cost, scaled so the passes sum to `est_usd` when one is given.
    to_run = [p for p in passes if p["todo"]]
    costs = pass_costs(rows, variants, roles, cfg, guide_path, batch_size, guide_mode)
    plan_total = sum(costs.values())
    stamp_utc = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for p in to_run:
        plan_usd = costs.get((p["role"], p["variant"]), 0.0)
        if est_usd is None:
            p["est"] = round(plan_usd, 6)
        elif plan_total:
            p["est"] = round(float(est_usd) * plan_usd / plan_total, 6)
        else:
            p["est"] = round(float(est_usd) / len(to_run), 6)
        p["run_id"] = f"{out_dir.name}-{p['role']}-{p['variant']}-{thinking}-{stamp_utc}"

    reserved, measured, total_spent = [], {}, 0.0
    try:
        for p in to_run:
            try:
                ledger.reserve(p["ledger_provider"], p["run_id"], p["est"], envelope=envelope,
                               note=f"live label run {p['role']}-{p['variant']} into {out_dir.name}")  # fmt: skip
            except ledger.LedgerRefused as exc:
                raise StopRun(f"ledger refused {p['run_id']}: {exc}") from exc
            reserved.append(p)
        for p in to_run:
            ctl = Adaptive(concurrency, start=start)
            caps = [total_spent + p["est"]]
            if max_usd is not None:
                caps.append(max_usd)
            p["entered"] = True
            try:
                stats = run_pool(p["config_provider"], p["name"], p["key"], p["todo"], p["variant"], guide_path,
                                 p["path"], ctl, p["extra"], total_spent, min(caps), call, batch_size,
                                 batch_max_tokens, p["fields"], guide_mode)  # fmt: skip
            except BaseException as exc:
                spent = getattr(exc, "spent_usd", None)  # the rows done before the stop, when the pool counted them
                if spent is not None:
                    measured[p["run_id"]] = spent
                if getattr(exc, "stats", None):
                    write_stats(out_dir, exc.stats, p, thinking, concurrency, envelope, stopped=str(exc))
                raise
            p["done"] = True
            measured[p["run_id"]] = stats["spent_usd"]
            total_spent += stats["spent_usd"]
            write_stats(out_dir, stats, p, thinking, concurrency, envelope)
    finally:
        for p in reserved:
            usd = measured.get(p["run_id"])
            note = f"live label run {p['role']}-{p['variant']}"
            if usd is None:
                usd = 0.0
                note += ": no request counted (it failed before its first row)" if p.get("entered") else ": not started"
            elif not p.get("done"):
                note += ": measured cost of the rows done before the run stopped"
            try:
                ledger.settle(p["run_id"], usd, note=note)
            except Exception as exc:  # never mask the run's own error with a ledger problem
                print(f"ledger settle failed for {p['run_id']}: {exc}", file=sys.stderr)


def write_stats(out_dir, stats, p, thinking, concurrency, envelope, stopped=None):
    """Add the run fields to a pass's stats and append the line to stats.jsonl (a stopped pass says why)."""
    stats.update({"role": p["role"], "variant": p["variant"], "thinking": thinking,
                  "model": p["config_provider"]["model"], "concurrency_max": concurrency,
                  "envelope": envelope, "run_id": p["run_id"], "reserved_usd": p["est"]})  # fmt: skip
    if stopped:
        stats["stopped"] = stopped
    print(json.dumps(stats))
    with (Path(out_dir) / "stats.jsonl").open("a") as fh:
        fh.write(json.dumps(stats) + "\n")


def check_resume(path, fields, allow_mixed=False):
    """Abort a resume that would put a second provenance in one file: another guide, another prompt, or old rows
    without a stamp. `allow_mixed` skips the check."""
    if allow_mixed:
        return
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        for key in ("guide_sha256", "prompt_variant"):
            old = rec.get(key)
            if old is None:
                raise StopRun(
                    f"{path}: row {rec.get('id')!r} has no {key}; move the file away or pass --allow-mixed-provenance"
                )
            if old != fields[key]:
                raise StopRun(
                    f"{path}: row {rec.get('id')!r} has {key} {old!r}, this run uses {fields[key]!r}; "
                    f"use a new --out-dir or pass --allow-mixed-provenance"
                )


def dry_run_records(rows, variant, model, batch_size=BATCH_SIZE):
    """Stub label records in the shape the live run writes: `unsure`, no usage. No request is sent."""
    base = {"raw": "", "parsed": dict(UNSURE), "usage": {"prompt_tokens": 0, "completion_tokens": 0}, "model": model,
            "latency_s": 0.0, "attempts": 0, "n429": 0, "retried_longer": False}  # fmt: skip
    if variant not in BATCH_VARIANTS:
        return [{"id": row["id"], **base} for row in rows]
    recs = []
    for chunk in chunks(batch_order(rows), batch_size):
        for position, row in enumerate(chunk, 1):
            recs.append({"id": row["id"], **base, "position": position, "batch_size": len(chunk),
                         "missing_first": False, "reask_rounds": 0, "first_reply_head": "",
                         "request_id": chunk[0]["id"]})  # fmt: skip
    return recs


def dry_run(rows, variants, roles, cfg, guide_path, out_dir, thinking="on", batch_size=BATCH_SIZE,
            guide_mode="excerpt"):  # fmt: skip
    """Write one stub label row per row, with the five provenance fields, under <out-dir>/dryrun/.
    No network and no key. A live run never resumes from these files. Returns the paths written."""
    out = Path(out_dir) / "dryrun"
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for role in roles:
        _, prov = role_provider(cfg, role)
        for variant in variants:
            fields = stamp(guide_path, variant, thinking, batch_size, guide_mode)
            _warn_unknown_commit(fields)
            path = out / f"{role}-{variant}{_suffix(thinking)}.jsonl"
            with path.open("w") as fh:
                for rec in dry_run_records(rows, variant, prov["model"], batch_size):
                    rec.update(fields)
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            paths.append(path)
    return paths


def load_rows(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", default=None)
    ap.add_argument("--check-models", action="store_true",
                    help="GET /models per provider and exit 4 if any configured model id is not listed")  # fmt: skip
    ap.add_argument("--variants", default="bare,guide")
    ap.add_argument("--roles", default="teacher1,teacher2")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--guide", default=str(DEFAULT_GUIDE))
    ap.add_argument("--guide-mode", choices=GUIDE_MODES, default="excerpt",
                    help="guide text sent in teacher prompts: excerpt (@4, default), full (@2), or part1 (@3)")  # fmt: skip
    ap.add_argument("--out-dir", default="data/processed/batch1")
    ap.add_argument("--max-usd", type=float, default=None,
                    help="stop a live run when its measured cost passes this; a pass also stops at its reserve")  # fmt: skip
    ap.add_argument("--envelope", default=None,
                    help="approved spend envelope; required with --live, checked by the ledger")  # fmt: skip
    ap.add_argument("--est-usd", type=float, default=None,
                    help="estimate of the live run in USD; default: the cost of its own plan")  # fmt: skip
    ap.add_argument("--only-disagree", default=None, metavar="ROLE_A,ROLE_B",
                    help="send only rows where these two roles disagree (for the tiebreak)")  # fmt: skip
    ap.add_argument("--concurrency", type=int, default=1, metavar="N",
                    help="max requests in flight; above 1 it adapts to 429s (start 4, double, halve on bursts)")  # fmt: skip
    ap.add_argument("--start-concurrency", type=int, default=START_CONCURRENCY, metavar="N",
                    help="first limit of the adaptive run (burst tests start high)")  # fmt: skip
    ap.add_argument("--thinking", choices=("on", "off"), default="on",
                    help="off adds the provider's reasoning_off request fields; writes <role>-<variant>-nothink.jsonl")  # fmt: skip
    ap.add_argument("--disagree-thinking", choices=("on", "off"), default=None,
                    help="with --only-disagree: which teacher files to compare (default: the --thinking value)")  # fmt: skip
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE, metavar="N",
                    help="rows per request for the batch variants (default 16)")  # fmt: skip
    ap.add_argument("--batch-max-tokens", type=int, default=None, metavar="N",
                    help="reply limit of a batch request (default: provider batch_max_tokens, else 6000)")  # fmt: skip
    ap.add_argument("--limit-rows", type=int, default=None, metavar="N",
                    help="use only the first N rows after the batch order (smoke runs)")  # fmt: skip
    ap.add_argument("--live", action="store_true", help="call the providers (default: plan only)")
    ap.add_argument("--dry-run", action="store_true",
                    help="write stub label rows with their provenance under <out-dir>/dryrun/; no network, no key")  # fmt: skip
    ap.add_argument(
        "--allow-mixed-provenance", action="store_true", help="append to a file that holds another provenance"
    )
    ap.add_argument("--allow-unknown-commit", action="store_true", help="allow --live when git_commit is unknown")
    ap.add_argument("--yes", action="store_true", help="allow --live without a terminal or a prompt")
    args = ap.parse_args(argv)
    if args.concurrency < 1:
        ap.error("--concurrency must be at least 1")
    if args.live and args.dry_run:
        ap.error("--live and --dry-run do not go together")
    if args.live and not args.envelope:
        ap.error("--live needs --envelope NAME (the approved spend envelope)")
    if args.est_usd is not None and args.est_usd < 0:
        ap.error("--est-usd must not be negative")
    variants = args.variants.split(",")
    roles = args.roles.split(",")
    for v in variants:
        if v not in VARIANTS:
            ap.error(f"unknown variant {v!r}")
    if args.live and not args.yes and not sys.stdin.isatty():
        print("refused: --live needs a terminal, or --yes when there is none", file=sys.stderr)
        raise SystemExit(2)
    cfg = json.loads(Path(args.config).read_text())
    if args.check_models:
        try:
            problems = check_models(cfg)
        except StopRun as exc:
            print(f"STOP: {exc}", file=sys.stderr)
            raise SystemExit(3)
        if problems:
            for name, model in problems:
                print(f"model not listed by the provider: {name} {model}", file=sys.stderr)
            raise SystemExit(4)
        print("all configured models are listed")
        return 0
    if not args.sample:
        ap.error("--sample is required")
    rows = load_rows(args.sample)
    if args.limit_rows:
        rows = batch_order(rows)[: args.limit_rows]
    if args.batch_size < 1:
        ap.error("--batch-size must be at least 1")
    print_plan(plan(rows, variants, roles, cfg, args.guide, args.batch_size, args.guide_mode), cfg, len(rows), variants)
    if args.dry_run:
        for path in dry_run(rows, variants, roles, cfg, args.guide, args.out_dir, args.thinking, args.batch_size,
                            args.guide_mode):  # fmt: skip
            print(f"wrote {path}")
        return 0
    if not args.live:
        print("plan only: no request sent, no key read. Add --live to send them, or --dry-run to write stub rows.")
        return 0
    print(f"envelope: {args.envelope}  " + (f"est ${args.est_usd:.4f} (plan scaled)" if args.est_usd is not None
                                           else "est: the plan cost of each pass"))  # fmt: skip
    if not args.yes and input("send these requests? type yes: ").strip() != "yes":
        print("not sent")
        return 1
    try:
        problems = check_models(cfg, role_provider_names(cfg, roles))
        if problems:
            for name, model in problems:
                print(f"model not listed by the provider: {name} {model}", file=sys.stderr)
            raise SystemExit(4)
        only = tuple(args.only_disagree.split(",")) if args.only_disagree else None
        run_live(rows, variants, roles, cfg, args.guide, Path(args.out_dir), args.max_usd, only, args.concurrency,
                 args.thinking, start=args.start_concurrency, disagree_thinking=args.disagree_thinking,
                 batch_size=args.batch_size, batch_max_tokens=args.batch_max_tokens,
                 allow_mixed_provenance=args.allow_mixed_provenance,
                 allow_unknown_commit=args.allow_unknown_commit,
                 envelope=args.envelope, est_usd=args.est_usd, guide_mode=args.guide_mode)  # fmt: skip
    except ModelNotFound as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        raise SystemExit(4)
    except StopRun as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        raise SystemExit(3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
