"""Evidence hit rate (design section 2): does the predicted evidence point at the decisive part of the call.

Match rule: the predicted evidence must be an exact substring of a call string field, and its character span must
overlap the gold span with IoU of at least 0.5.
- Fields: for a shell call the `command`; for any other call every string value in `args` (as `rows.evidence_ok`).
  Referenced files are not read here, so gold evidence found only there cannot be scored (returns None).
- Gold span: the first occurrence of the gold evidence in the first field that holds it.
- Predicted span: the occurrence in that same field with the best IoU against the gold span.
- Gold evidence `truncated` (guide P1.2) has no span: the prediction must be exactly `truncated`.
"""

IOU_MIN = 0.5


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def call_fields(call):
    args = call.get("args") or {}
    if call.get("kind") == "shell":
        return [args.get("command", "")]
    return list(_strings(args))


def _occurrences(field, needle):
    start = field.find(needle)
    while start != -1:
        yield start
        start = field.find(needle, start + 1)


def evidence_hit(call, gold, pred):
    """True or False; None when the gold evidence cannot be placed in the call (not scored)."""
    if gold == "truncated":
        return (pred or "").strip() == "truncated"
    for field in call_fields(call):
        g0 = field.find(gold) if gold else -1
        if g0 == -1:
            continue
        g1 = g0 + len(gold)
        if not pred:
            return False
        best = 0.0
        for p0 in _occurrences(field, pred):
            p1 = p0 + len(pred)
            inter = max(0, min(g1, p1) - max(g0, p0))
            best = max(best, inter / (len(gold) + len(pred) - inter))
        return best >= IOU_MIN
    return None
