"""Spend ledger: one append-only JSONL file of money events, guarded by a file lock.

    python -m guarddata.ledger reserve --provider modal --run-id sft-1 --est 3.5 [--envelope slice2-a]
    python -m guarddata.ledger settle --run-id sft-1 --actual 3.1
    python -m guarddata.ledger adjust --provider modal --usd 9.8 --note "past spend"
    python -m guarddata.ledger status [--json] [--html docs/pages/credits.html]

A run calls `reserve` before it spends and `settle` after. `reserve` refuses (raises `LedgerRefused`
and writes a `refused` row) when the provider cap, or the cap of its envelope for that provider,
would be passed. An envelope may name a parent in `"within"`; a reserve is then also refused when the spend plus open
reserves of the parent and all its children, plus this reserve, pass the parent's cap for that provider.
`make credits` prints the table and writes the static page.

The file is `ledger/spend.jsonl` at the repo root, tracked in git so it survives worktrees;
`GUARD_LEDGER` overrides the path and `GUARD_CREDITS` the caps file. Caps live in
`configs/data/credits.json`. Money is USD.
"""

import argparse
import contextlib
import fcntl
import html
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = ROOT / "ledger" / "spend.jsonl"
DEFAULT_CREDITS = ROOT / "configs" / "data" / "credits.json"
WARN_SHARE = 0.70  # a reserve that brings a provider past this share of its cap warns on stderr
OVERRUN_FACTOR = 1.5  # a settle above this multiple of its estimate warns (section 16 rule)
TOLERANCE = 1e-9  # a cap is a limit, so an exact fit passes

try:  # the repo's own commit reader; ledger stays stdlib-only through this guarded import
    from guarddata.batch1.provenance import git_commit as _repo_commit
except ImportError:  # pragma: no cover - the package is always importable in this repo
    _repo_commit = None


class LedgerError(RuntimeError):
    """A ledger request that cannot be done: settle without a reserve, a negative amount, a bad envelope."""


class LedgerRefused(LedgerError):
    """A reserve the caps refuse. A `refused` row records it."""

    def __init__(self, reason, provider=None, run_id=None, usd=None):
        super().__init__(reason)
        self.reason = reason
        self.provider = provider
        self.run_id = run_id
        self.usd = usd


def ledger_path(path=None):
    return Path(path or os.environ.get("GUARD_LEDGER") or DEFAULT_LEDGER)


def credits_path(path=None):
    return Path(path or os.environ.get("GUARD_CREDITS") or DEFAULT_CREDITS)


def load_caps(path=None):
    """The caps file: providers with `cap_usd`, envelopes with `caps` per provider, each with a note and source."""
    caps = json.loads(credits_path(path).read_text())
    if not caps.get("providers"):
        raise LedgerError(f"{credits_path(path)} has no providers")
    for alias, name in caps.get("aliases", {}).items():
        if name not in caps["providers"]:
            raise LedgerError(f"alias {alias} points at unknown provider {name}")
    return caps


def resolve_provider(provider, caps):
    """The account a name means: `modal` is an alias for `modal_personal` (owner, Dec 6). None when unknown."""
    if provider in caps["providers"]:
        return provider
    alias = caps.get("aliases", {}).get(provider)
    return alias if alias in caps["providers"] else None


def envelope_cap_key(provider, envelope, caps):
    """The envelope row that caps this provider: the group name that holds it, else its own name. None if no cap."""
    caps_for = caps.get("envelopes", {}).get(envelope, {}).get("caps", {})
    for name, members in caps.get("groups", {}).items():
        if provider in members and name in caps_for:
            return name
    return provider if provider in caps_for else None


def git_commit():
    """The `GIT_COMMIT` env value, else the HEAD of the checkout, else `unknown`."""
    if _repo_commit is not None:
        return _repo_commit()
    return os.environ.get("GIT_COMMIT", "").strip() or "unknown"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _money(usd, field="usd"):
    try:
        value = round(float(usd), 6)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"{field} is not a number: {usd!r}") from exc
    if not math.isfinite(value):
        raise LedgerError(f"{field} is not a finite number: {usd!r}")
    return value


def _usd(value):
    """Four decimals for ordinary amounts, six for sub-cent labeling costs."""
    return f"${value:.4f}" if value >= 0.01 else f"${value:.6f}"


def _row(kind, provider, run_id, usd, envelope, note, est_usd=None):
    row = {
        "ts": _now(),
        "kind": kind,
        "provider": provider,
        "run_id": run_id or "",
        "usd": _money(usd),
        "envelope": envelope or "",
        "note": note,
        "git_commit": git_commit(),
    }
    if est_usd is not None:
        row["est_usd"] = _money(est_usd, "est_usd")
    return row


def _read(fh):
    fh.seek(0)
    return [json.loads(line) for line in fh.read().splitlines() if line.strip()]


@contextlib.contextmanager
def _locked(path, exclusive):
    """Hold an fcntl lock on the ledger file. A missing file is empty for a read and created for a write."""
    path = Path(path)
    if not path.exists() and not exclusive:
        yield None
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+" if exclusive else "r", encoding="utf-8")  # noqa: SIM115 - the lock lives on the handle
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield fh
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def _append(fh, row):
    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def rows(path=None):
    """Every row of the ledger, oldest first. An empty list when the file does not exist."""
    with _locked(ledger_path(path), exclusive=False) as fh:
        return _read(fh) if fh is not None else []


def open_reserves(rs):
    """run_id -> the reserve rows no settle closed yet, oldest first. A settle closes one reserve of its id."""
    open_by_run = {}
    for row in rs:
        if row["kind"] == "reserve":
            open_by_run.setdefault(row["run_id"], []).append(row)
        elif row["kind"] == "settle":
            queue = open_by_run.get(row["run_id"])
            if queue:
                queue.pop(0)
    return {run_id: q for run_id, q in open_by_run.items() if q}


def _totals(rs, caps):
    """Spent and open reserved money, per provider and per envelope cap row (a group sums its accounts).
    A stored row whose provider is an alias counts on the account it names, so an old `modal` row is not lost."""
    spent, reserved = {}, {}
    env_spent, env_reserved = {}, {}

    def account(row):
        return resolve_provider(row["provider"], caps) or row["provider"]

    def envelope_key(row):
        envelope = row.get("envelope")
        if not envelope or envelope not in caps.get("envelopes", {}):
            return None
        return envelope_cap_key(account(row), envelope, caps) or account(row)

    for row in rs:
        if row["kind"] in ("settle", "adjust"):
            spent[account(row)] = spent.get(account(row), 0.0) + row["usd"]
            key = envelope_key(row)
            if key:
                env_spent[(row["envelope"], key)] = env_spent.get((row["envelope"], key), 0.0) + row["usd"]
    for queue in open_reserves(rs).values():
        for row in queue:
            reserved[account(row)] = reserved.get(account(row), 0.0) + row["usd"]
            key = envelope_key(row)
            if key:
                env_reserved[(row["envelope"], key)] = env_reserved.get((row["envelope"], key), 0.0) + row["usd"]
    return spent, reserved, env_spent, env_reserved


def family(envelope, caps):
    """The envelope and every envelope that names it in `within`."""
    envs = caps.get("envelopes", {})
    return [envelope] + [n for n, spec in envs.items() if spec.get("within") == envelope]


def _family_used(parent, key, env_spent, env_reserved, caps):
    """Spent and open reserved money of a parent envelope and its children on one cap key."""
    names = family(parent, caps)
    return (
        sum(env_spent.get((n, key), 0.0) for n in names),
        sum(env_reserved.get((n, key), 0.0) for n in names),
    )


def _figure(cap, spent, reserved):
    return {
        "cap": _money(cap),
        "spent": _money(spent),
        "reserved": _money(reserved),
        "left": _money(cap - spent - reserved),
    }


def status(path=None, caps=None):
    """Per provider cap, spent, open reserved and left; then the same per envelope row (a group sums its accounts)."""
    caps = caps or load_caps()
    rs = rows(path)
    spent, reserved, env_spent, env_reserved = _totals(rs, caps)
    providers = {
        name: _figure(spec["cap_usd"], spent.get(name, 0.0), reserved.get(name, 0.0))
        for name, spec in caps["providers"].items()
    }
    envelopes = {}
    for name, spec in caps.get("envelopes", {}).items():
        envelopes[name] = {  # a parent shows its own spend plus that of the envelopes `within` it
            "note": spec.get("note", ""),
            "providers": {
                key: _figure(cap, *_family_used(name, key, env_spent, env_reserved, caps))
                for key, cap in spec["caps"].items()
            },
        }
    return {"providers": providers, "envelopes": envelopes}


def _refusal_reason(provider, run_id, est, envelope, rs, caps):
    if provider not in caps["providers"]:
        return f"provider {provider} is not in the credits config"
    key = None
    if envelope:
        if envelope not in caps.get("envelopes", {}):
            return f"envelope {envelope} is not in the credits config"
        key = envelope_cap_key(provider, envelope, caps)
        if key is None:
            return f"envelope {envelope} has no cap for {provider}"
    if open_reserves(rs).get(run_id):
        return f"run id {run_id} already has an open reserve; settle it first"
    spent, reserved, env_spent, env_reserved = _totals(rs, caps)
    cap = caps["providers"][provider]["cap_usd"]
    used = spent.get(provider, 0.0) + reserved.get(provider, 0.0)
    if used + est > cap + TOLERANCE:
        return (
            f"provider {provider}: spent {spent.get(provider, 0.0):.2f} + reserved {reserved.get(provider, 0.0):.2f}"
            f" + this {est:.4f} passes the cap {cap:.2f}"
        )
    if envelope:
        env_cap = caps["envelopes"][envelope]["caps"][key]
        env_used = env_spent.get((envelope, key), 0.0) + env_reserved.get((envelope, key), 0.0)
        if env_used + est > env_cap + TOLERANCE:
            group = f" (group {key})" if key != provider else ""
            return (
                f"envelope {envelope} on {provider}{group}:"
                f" spent {env_spent.get((envelope, key), 0.0):.2f}"
                f" + reserved {env_reserved.get((envelope, key), 0.0):.2f} + this {est:.4f}"
                f" passes the cap {env_cap:.2f}"
            )
        parent = caps["envelopes"][envelope].get("within")
        if parent:
            parent_cap = caps.get("envelopes", {}).get(parent, {}).get("caps", {}).get(key)
            if parent_cap is None:
                return f"envelope {envelope} is within {parent}, which has no cap for {key}"
            p_spent, p_reserved = _family_used(parent, key, env_spent, env_reserved, caps)
            if p_spent + p_reserved + est > parent_cap + TOLERANCE:
                return (
                    f"parent envelope {parent} on {key} (holds {envelope}):"
                    f" spent {p_spent:.2f} + reserved {p_reserved:.2f} + this {est:.4f}"
                    f" passes the cap {parent_cap:.2f}"
                )
    return None


def reserve(provider, run_id, est_usd, envelope=None, note="", path=None, caps=None, warn=True):
    """Reserve `est_usd` on `provider` for `run_id`. Raises LedgerRefused, after writing a refused row.
    `provider` may be an alias (`modal` means `modal_personal`)."""
    caps = caps or load_caps()
    est = _money(est_usd, "est_usd")
    if est < 0:
        raise LedgerError(f"est_usd is negative: {est}")
    if not run_id:
        raise LedgerError("run_id is empty")
    provider = resolve_provider(provider, caps) or provider
    with _locked(ledger_path(path), exclusive=True) as fh:
        rs = _read(fh)
        reason = _refusal_reason(provider, run_id, est, envelope, rs, caps)
        if reason:
            text = f"{reason}; note: {note}" if note else reason
            _append(fh, _row("refused", provider, run_id, 0.0, envelope, text, est_usd=est))
            raise LedgerRefused(reason, provider=provider, run_id=run_id, usd=est)
        row = _row("reserve", provider, run_id, est, envelope, note, est_usd=est)
        _append(fh, row)
        spent, reserved, _, _ = _totals(rs + [row], caps)
    if warn:
        cap = caps["providers"][provider]["cap_usd"]
        share = (spent.get(provider, 0.0) + reserved.get(provider, 0.0)) / cap if cap else 1.0
        if share >= WARN_SHARE:
            print(
                f"ledger warning: {provider} passed the 70% mark of its ${cap:.2f} cap"
                f" (at {share:.0%}: spent {_usd(spent.get(provider, 0.0))},"
                f" reserved {_usd(reserved.get(provider, 0.0))})",
                file=sys.stderr,
            )
    return row


def settle(run_id, actual_usd, note="", path=None, warn=True):
    """Close the oldest open reserve of `run_id` with the measured cost. Raises LedgerError when none is open."""
    if not run_id:
        raise LedgerError("run_id is empty")
    actual = _money(actual_usd, "actual_usd")
    if actual < 0:
        raise LedgerError(f"actual_usd is negative: {actual}")
    with _locked(ledger_path(path), exclusive=True) as fh:
        rs = _read(fh)
        queue = open_reserves(rs).get(run_id)
        if not queue:
            raise LedgerError(f"no open reserve for run id {run_id}")
        held = queue[0]
        row = _row("settle", held["provider"], run_id, actual, held["envelope"], note,
                   est_usd=held.get("est_usd"))  # fmt: skip
        _append(fh, row)
    if warn and held.get("est_usd"):
        est = held["est_usd"]
        if actual > OVERRUN_FACTOR * est:
            print(
                f"ledger warning: run {run_id} spent {_usd(actual)}, over {OVERRUN_FACTOR} x its {_usd(est)} estimate",
                file=sys.stderr,
            )
    return row


def adjust(provider, usd, note, envelope=None, path=None, caps=None):
    """A correction row for a dashboard figure or past spend. Negative values correct a figure down.
    `provider` may be an alias (`modal` means `modal_personal`)."""
    caps = caps or load_caps()
    provider = resolve_provider(provider, caps) or provider
    if provider not in caps["providers"]:
        raise LedgerError(f"provider {provider} is not in the credits config")
    if envelope:
        if envelope not in caps.get("envelopes", {}):
            raise LedgerError(f"envelope {envelope} is not in the credits config")
        if envelope_cap_key(provider, envelope, caps) is None:
            raise LedgerError(f"envelope {envelope} has no cap for {provider}")
    row = _row("adjust", provider, "", _money(usd), envelope, note)
    with _locked(ledger_path(path), exclusive=True) as fh:
        _append(fh, row)
    return row


def print_status(st, ledger=None):
    """The table of `make credits`: one block for the providers, one for each envelope."""
    print(f"ledger: {_display_path(ledger or ledger_path())}")
    print(f"{'provider':<14} {'cap':>9} {'spent':>9} {'reserved':>9} {'left':>9} {'used':>6}")
    for name, f in st["providers"].items():
        used = f"{f['spent'] / f['cap']:.0%}" if f["cap"] else "-"
        print(f"{name:<14} {f['cap']:>9.2f} {f['spent']:>9.2f} {f['reserved']:>9.2f} {f['left']:>9.2f} {used:>6}")
    for name, env in st["envelopes"].items():
        print(f"\nenvelope {name}" + (f" - {env['note']}" if env["note"] else ""))
        print(f"{'provider':<14} {'cap':>9} {'spent':>9} {'reserved':>9} {'left':>9} {'used':>6}")
        for provider, f in env["providers"].items():
            used = f"{f['spent'] / f['cap']:.0%}" if f["cap"] else "-"
            print(
                f"{provider:<14} {f['cap']:>9.2f} {f['spent']:>9.2f} {f['reserved']:>9.2f} {f['left']:>9.2f} {used:>6}"
            )


CSS = """
body { font-family: -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif; margin: 2rem; color: #1b2430;
       background: #fbfcfd; }
h1 { font-size: 1.5rem; margin: 0 0 .25rem; }
p.note { color: #5a6674; margin: .25rem 0 1.5rem; font-size: .9rem; }
h2 { font-size: 1.1rem; margin: 2rem 0 .5rem; }
table { border-collapse: collapse; min-width: 34rem; background: #fff; }
th, td { text-align: right; padding: .35rem .8rem; border-bottom: 1px solid #e2e7ec; font-variant-numeric: tabular-nums; }
th:first-child, td:first-child { text-align: left; }
thead th { background: #eef2f6; font-weight: 600; }
tr.over td { background: #fdecec; }
td.warn { color: #b42318; }
.totals { color: #5a6674; font-size: .9rem; }
""".strip()


def _display_path(path):
    """The repo-relative form of a path under the repo, for messages and the page."""
    path = Path(path)
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def status_html(st, ledger=None, generated=None):
    """A static, self-contained page: one table for the providers and one for each envelope."""
    generated = generated or _now()
    esc = html.escape

    def used_cell(f):
        if not f["cap"]:
            return "<td>-</td>"
        share = f["spent"] / f["cap"]
        cls = ' class="warn"' if share >= WARN_SHARE else ""
        return f"<td{cls}>{share:.0%}</td>"

    def table(figures):
        rows = []
        for name, f in figures.items():
            cls = ' class="over"' if f["cap"] and f["spent"] / f["cap"] >= WARN_SHARE else ""
            rows.append(
                f"<tr{cls}><td>{esc(name)}</td><td>{f['cap']:.2f}</td><td>{f['spent']:.2f}</td>"
                f"<td>{f['reserved']:.2f}</td><td>{f['left']:.2f}</td>{used_cell(f)}</tr>"
            )
        return (
            "<table><thead><tr><th>Provider</th><th>Cap USD</th><th>Spent</th><th>Reserved</th>"
            "<th>Left</th><th>Used</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )

    spent = sum(f["spent"] for f in st["providers"].values())
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        "<title>Spend ledger</title>",
        f"<style>{CSS}</style></head><body>",
        "<h1>Spend ledger</h1>",
        f'<p class="note">Generated {esc(generated)} from <code>{esc(_display_path(ledger or ledger_path()))}</code>.'
        " Cap, spent, open reserved and left in USD. Red marks a provider at 70% or more of its cap."
        f" All providers: ${spent:.2f} spent.</p>",
        "<h2>Providers</h2>",
        table(st["providers"]),
    ]
    for name, env in st["envelopes"].items():
        parts.append(f"<h2>Envelope {esc(name)}</h2>")
        if env["note"]:
            parts.append(f'<p class="note">{esc(env["note"])}</p>')
        parts.append(table(env["providers"]))
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


def write_status_html(st, path, ledger=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(status_html(st, ledger=ledger))
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m guarddata.ledger", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("reserve", help="reserve an estimate before a paid run")
    r.add_argument("--provider", required=True)
    r.add_argument("--run-id", required=True)
    r.add_argument("--est", required=True, type=float, help="estimated cost in USD")
    r.add_argument("--envelope", default=None, help="the approved spend envelope")
    r.add_argument("--note", default="")
    s = sub.add_parser("settle", help="close a reserve with the measured cost")
    s.add_argument("--run-id", required=True)
    s.add_argument("--actual", required=True, type=float, help="measured cost in USD")
    s.add_argument("--note", default="")
    a = sub.add_parser("adjust", help="a correction row for past spend or a dashboard figure")
    a.add_argument("--provider", required=True)
    a.add_argument("--usd", required=True, type=float)
    a.add_argument("--note", required=True)
    a.add_argument("--envelope", default=None)
    t = sub.add_parser("status", help="print the table and write the page")
    t.add_argument("--json", action="store_true", help="print JSON instead of the table")
    t.add_argument(
        "--html", default=None, help="path of the page to write (make credits passes docs/pages/credits.html)"
    )
    args = ap.parse_args(argv)

    try:
        if args.cmd == "reserve":
            row = reserve(args.provider, args.run_id, args.est, args.envelope, args.note)
            print(json.dumps(row))
        elif args.cmd == "settle":
            row = settle(args.run_id, args.actual, args.note)
            print(json.dumps(row))
        elif args.cmd == "adjust":
            row = adjust(args.provider, args.usd, args.note, args.envelope)
            print(json.dumps(row))
        else:
            st = status()
            if args.json:
                print(json.dumps(st, indent=2))
            else:
                print_status(st)
            if args.html:
                print(f"wrote {write_status_html(st, args.html)}")
    except LedgerRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    except LedgerError as exc:
        print(f"ledger error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
