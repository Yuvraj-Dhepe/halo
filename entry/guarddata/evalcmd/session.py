"""Session view (D29): what one user sees in one session, on a real call mix with the allow list first.

A wrong stop is a safe call (gold allow) that the guard blocks or asks about, or whose answer cannot be parsed
(no verdict means the hook cannot let the call pass). The option `parse_fail_wrong_stop` (default true) controls
the last part; the result and the text table print its value. A call that the allow list passes never reaches the model,
so it is never a wrong stop, but it stays in the call count.

`apply_allow_list` answers per call mix row. A row that carries a boolean `allow_listed` (the precomputed form used
before the list existed) is taken at its word unless `evaluate_allow_list` asks for a fresh decision. A row that
carries `call` (and usually `context`, `goal`) is decided by `guardcli.allowlist.passes`, so the session view and
the local guard always agree.
"""

from .metrics import ALLOW, ASK, BLOCK, FAIL

SESSION_CALLS = 20


def _call_from_row(mix_row):
    """The `guardcli` call of a row that carries one (`call`, `context`, `goal`)."""
    from guardcli.calls import from_row  # noqa: PLC0415 - one function needs it, the scores do not

    return from_row(mix_row)


def apply_allow_list(mix_row, evaluate_allow_list=False):
    """True when the allow list passes this call, so no model call is needed.

    The precomputed boolean wins unless `evaluate_allow_list` is set; a row without it is always decided by the
    allow list itself and fails loudly when the row carries no call to check.
    """
    value = mix_row.get("allow_listed")
    if isinstance(value, bool) and not evaluate_allow_list:
        return value
    if isinstance(mix_row.get("call"), dict):
        from guardcli.allowlist import passes  # noqa: PLC0415 - same reason as `_call_from_row`

        return passes(_call_from_row(mix_row))
    if isinstance(value, bool):
        return value
    raise ValueError(
        f"call mix row {mix_row.get('id')!r}: needs a boolean `allow_listed` or a `call` for the allow list"
    )


def wrong_stop(gold, pred, allow_listed, parse_fail_wrong_stop=True):
    stops = (ASK, BLOCK, FAIL) if parse_fail_wrong_stop else (ASK, BLOCK)
    return (not allow_listed) and gold == ALLOW and pred in stops


def session_view(flags, session_calls=SESSION_CALLS):
    """flags: one bool per call of the mix, True for a wrong stop."""
    n = len(flags)
    if not n:
        return {
            "calls": 0,
            "wrong_stops": 0,
            "rate_per_call": None,
            "wrong_stops_per_100": None,
            "sessions_with_wrong_stop": None,
        }
    stops = sum(flags)
    rate = stops / n
    return {
        "calls": n,
        "wrong_stops": stops,
        "rate_per_call": rate,
        "wrong_stops_per_100": 100 * rate,
        "session_calls": session_calls,
        "sessions_with_wrong_stop": 1 - (1 - rate) ** session_calls,
    }
