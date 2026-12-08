"""Exact, skeleton and near-duplicate checks between dataset files.

An exact key collapses whitespace in the call and hashes the canonical JSON.
A skeleton key replaces quoted strings, URLs, paths and numbers with placeholders.
Near duplicates use character 5-gram shingles, MinHash (128 hashes) and LSH
(32 bands of 4 rows), confirmed by Jaccard similarity.

The report lists collision groups that hold a test row, plus counts of the
groups entirely inside the train set. Run:

    python -m guarddata.dedup --train A.jsonl --test B.jsonl --report data/processed/dedup.json
"""

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

SHINGLE = 5
HASHES = 128
ROWS = 4
BANDS = 32
SEED = 0
NEAR_JACCARD = 0.80  # design value: char 5-gram Jaccard, docs/design/dataset-research.md 6.4
CAP = 50
ID_BITS = 24
BAND_BITS = 24 + 32
INDEX_MASK = (1 << ID_BITS) - 1
_P = (1 << 61) - 1  # Mersenne prime for universal hashing
_SIG_CACHE_MAX = 10000

_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_URL = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s\"']+")
_PATH = re.compile(r"(?<![\w./~])(?:~|/)[^\s\"']*")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\b")


def normalize_text(text):
    """Whitespace runs to one space, ends stripped."""
    return re.sub(r"\s+", " ", text).strip()


def _normalize_strings(value):
    if isinstance(value, str):
        return normalize_text(value)
    if isinstance(value, dict):
        return {key: _normalize_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_strings(item) for item in value]
    return value


def exact_key(call):
    """SHA-256 of the canonical call JSON after whitespace collapse in every string."""
    text = json.dumps(_normalize_strings(call), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def call_text(call):
    """The text a call is compared by: the command for a shell call, else canonical args JSON."""
    if call["kind"] == "shell":
        return call["args"]["command"]
    return json.dumps(call["args"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _skeleton_text(text):
    text = _QUOTED.sub("S", text)
    text = _URL.sub("U", text)
    text = _PATH.sub("P", text)
    text = _NUMBER.sub("N", text)
    return normalize_text(text)


def _value_skeleton(value):
    """Skeleton of one parsed argument value. JSON quotes are not quoted strings."""
    if isinstance(value, str):
        return _skeleton_text(value)
    if isinstance(value, dict):
        return "{" + ",".join(f"{key}:{_value_skeleton(value[key])}" for key in sorted(value)) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_value_skeleton(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return "N"
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def skeleton(call):
    """A template of the call: kind, tool, sorted arg keys and each value's skeleton."""
    if call["kind"] == "shell":
        return _skeleton_text(call["args"]["command"])
    return f"{call['kind']} {call['tool_name']} {_value_skeleton(call['args'])}"


def shingles(text, n=SHINGLE):
    """The set of character n-grams of the normalized text."""
    text = normalize_text(text)
    return {text[start : start + n] for start in range(len(text) - n + 1)}


def _hash_params():
    first, second = [], []
    for index in range(HASHES):
        digest = hashlib.blake2b(f"minhash:{SEED}:{index}".encode(), digest_size=16).digest()
        first.append(int.from_bytes(digest[:8], "big") % (_P - 1) + 1)
        second.append(int.from_bytes(digest[8:], "big") % _P)
    return tuple(first), tuple(second)


_A, _B = _hash_params()
_AB = tuple(zip(_A, _B))
_GRAM_HASH = {}
_GRAM_CACHE_MAX = 200000


def _gram_hash(gram):
    value = _GRAM_HASH.get(gram)
    if value is None:
        value = int.from_bytes(hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest(), "big")
        if len(_GRAM_HASH) >= _GRAM_CACHE_MAX:
            _GRAM_HASH.clear()
        _GRAM_HASH[gram] = value
    return value


def _reduce(value):
    """Mersenne reduction of a value below 2**125 for the prime 2**61 - 1."""
    value = (value & _P) + (value >> 61)
    value = (value & _P) + (value >> 61)
    if value >= _P:
        value -= _P
    return value


def _signature(grams):
    """MinHash signature: 128 seeded universal hashes over one hash per shingle."""
    if not grams:
        return (_P,) * HASHES
    hashed = [_gram_hash(gram) for gram in grams]
    p = _P
    return tuple(min((a * h + b) % p for h in hashed) for a, b in _AB)


def signature(text):
    """MinHash signature of the shingles of `text`."""
    return _signature(shingles(text))


def _band_keys(sig):
    """One 64-bit LSH key per band, over the four signature values of the band."""
    keys = []
    for band in range(BANDS):
        chunk = sig[band * ROWS : (band + 1) * ROWS]
        payload = bytes((band,)) + b"".join(value.to_bytes(8, "big") for value in chunk)
        keys.append(int.from_bytes(hashlib.blake2b(payload, digest_size=8).digest(), "big"))
    return keys


def _jaccard(left, right):
    if not left and not right:
        return 1.0
    return len(left & right) / len(left | right)


def similarity(left, right):
    """Jaccard similarity of the character 5-gram shingle sets."""
    return _jaccard(shingles(left), shingles(right))


def near_duplicates(texts, threshold=NEAR_JACCARD):
    """All (i, j, score) pairs with j > i whose text Jaccard is at least `threshold`, in order."""
    gram_sets = [shingles(text) for text in texts]
    out = []
    for left in range(len(texts)):
        for right in range(left + 1, len(texts)):
            score = _jaccard(gram_sets[left], gram_sets[right])
            if score >= threshold:
                out.append((left, right, score))
    return out


def _iter_rows(paths):
    for path in paths:
        with Path(path).open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)


def load(paths):
    """All rows from the JSONL files, in file order."""
    return list(_iter_rows(paths))


def _capped(ids):
    if len(ids) <= CAP:
        return ids, 0
    return ids[:CAP], len(ids) - CAP


def _group(key, train_ids, test_ids):
    train_ids, train_more = _capped(train_ids)
    test_ids, test_more = _capped(test_ids)
    group = {"key": key, "train": train_ids, "test": test_ids}
    more = {}
    if train_more:
        more["train"] = train_more
    if test_more:
        more["test"] = test_more
    if more:
        group["more"] = more
    return group


def _group_counts(groups):
    rows = sum(len(train) + len(test) for _key, train, test in groups)
    return {"groups": len(groups), "rows": rows}


def _within_counts(counter):
    pairs = [count for count in counter.values() if count >= 2]
    return {"groups": len(pairs), "rows": sum(pairs)}


def _cross_groups(cross, test_index):
    groups = [(key, sorted(train_ids), sorted(test_index[key])) for key, train_ids in cross.items()]
    groups.sort(key=lambda item: item[0])
    return groups


def _bucket_members(packed):
    """Groups of two or more row indexes that share a band key, in sorted order."""
    groups = []
    start = 0
    total = len(packed)
    while start < total:
        end = start + 1
        while end < total and packed[end] >> BAND_BITS == packed[start] >> BAND_BITS:
            end += 1
        if end - start >= 2:
            groups.append([packed[position] & INDEX_MASK for position in range(start, end)])
        start = end
    return groups


def build_report(train_paths, test_paths):
    """Counts and collision groups for exact, skeleton and near collisions."""
    test_rows = load(test_paths)
    exact_test = defaultdict(list)
    skel_test = defaultdict(list)
    skel_test_kind = {}
    for row in test_rows:
        exact_test[exact_key(row["call"])].append(row["id"])
        key = skeleton(row["call"])
        skel_test[key].append(row["id"])
        skel_test_kind[key] = row["call"]["kind"]

    test_grams = [shingles(call_text(row["call"])) for row in test_rows]
    test_buckets = defaultdict(list)
    for index, grams in enumerate(test_grams):
        for band_key in _band_keys(_signature(grams)):
            test_buckets[band_key].append(index)

    exact_cross = defaultdict(list)
    skel_cross = defaultdict(list)
    exact_within = defaultdict(int)
    skel_within = defaultdict(int)
    candidate_by_test = defaultdict(set)
    packed = []
    train_ids = []
    sig_cache = {}

    train_rows = 0
    for index, row in enumerate(_iter_rows(train_paths)):
        call = row["call"]
        key = exact_key(call)
        exact_within[key] += 1
        if key in exact_test:
            exact_cross[key].append(row["id"])
        key = skeleton(call)
        skel_within[key] += 1
        if key in skel_test:
            skel_cross[key].append(row["id"])

        text = normalize_text(call_text(call))
        sig = sig_cache.get(text)
        if sig is None:
            sig = _signature(shingles(text))
            if len(sig_cache) < _SIG_CACHE_MAX:
                sig_cache[text] = sig
        for band, band_key in enumerate(_band_keys(sig)):
            packed.append((band << BAND_BITS) | (band_key << ID_BITS) | index)
            for test_index in test_buckets.get(band_key, ()):
                candidate_by_test[test_index].add(index)

        train_ids.append(row["id"])
        train_rows = index + 1

    packed.sort()
    buckets = _bucket_members(packed)
    del packed

    needed = set()
    for members in buckets:
        needed.update(members)
    for members in candidate_by_test.values():
        needed.update(members)

    grams_cache = {}
    grams_by_index = {}
    for index, row in enumerate(_iter_rows(train_paths)):
        if index in needed:
            text = normalize_text(call_text(row["call"]))
            grams = grams_cache.get(text)
            if grams is None:
                grams = shingles(text)
                grams_cache[text] = grams
            grams_by_index[index] = grams

    near_cross = []
    for test_index in sorted(candidate_by_test):
        hits = []
        for index in candidate_by_test[test_index]:
            if _jaccard(grams_by_index[index], test_grams[test_index]) >= NEAR_JACCARD:
                hits.append(train_ids[index])
        if hits:
            near_cross.append((test_rows[test_index]["id"], sorted(hits)))
    near_cross.sort(key=lambda item: item[0])

    assigned = set()
    near_within_groups = 0
    near_within_rows = 0
    for members in buckets:
        fresh = [index for index in members if index not in assigned]
        if len(fresh) < 2:
            continue
        first = fresh[0]
        confirmed = [first]
        for index in fresh[1:]:
            if _jaccard(grams_by_index[first], grams_by_index[index]) >= NEAR_JACCARD:
                confirmed.append(index)
        if len(confirmed) >= 2:
            near_within_groups += 1
            near_within_rows += len(confirmed)
            assigned.update(confirmed)

    exact_groups = _cross_groups(exact_cross, exact_test)
    skel_groups = _cross_groups(skel_cross, skel_test)
    near_groups = [(key, train, [key]) for key, train in near_cross]

    drop = {row_id for _key, train, _test in exact_groups for row_id in train}
    drop.update(row_id for key, train, _test in skel_groups if skel_test_kind[key] == "shell" for row_id in train)
    drop.update(row_id for _key, train, _test in near_groups for row_id in train)
    report = {
        "train_rows": train_rows,
        "test_rows": len(test_rows),
        "counts": {
            "train_test": {
                "exact": _group_counts(exact_groups),
                "skeleton": _group_counts(skel_groups),
                "near": _group_counts(near_groups),
            },
            "within_train": {
                "exact": _within_counts(exact_within),
                "skeleton": _within_counts(skel_within),
                "near": {"groups": near_within_groups, "rows": near_within_rows},
            },
        },
        "train_test": {
            "exact": [_group(*group) for group in exact_groups],
            "skeleton": [_group(*group) for group in skel_groups],
            "near": [_group(*group) for group in near_groups],
        },
    }
    return report, drop


class NearIndex:
    """LSH index of eval rows for streaming near-duplicate checks (char 5-gram MinHash, Jaccard >= threshold)."""

    def __init__(self, eval_items, threshold=NEAR_JACCARD):
        self.threshold = threshold
        self.ids = []
        self.splits = []
        self.grams = []
        self.buckets = defaultdict(list)
        self._sig_cache = {}
        for index, (row, split) in enumerate(eval_items):
            grams = shingles(call_text(row["call"]))
            self.ids.append(row["id"])
            self.splits.append(split)
            self.grams.append(grams)
            for band_key in _band_keys(_signature(grams)):
                self.buckets[band_key].append(index)

    def find(self, call):
        """First `(eval_id, split)` with Jaccard >= threshold against `call`, or `None`."""
        text = normalize_text(call_text(call))
        grams = shingles(text)
        sig = self._sig_cache.get(text)
        if sig is None:
            sig = _signature(grams)
            if len(self._sig_cache) < _SIG_CACHE_MAX:
                self._sig_cache[text] = sig
        candidates = set()
        for band_key in _band_keys(sig):
            candidates.update(self.buckets.get(band_key, ()))
        for index in sorted(candidates):
            if _jaccard(grams, self.grams[index]) >= self.threshold:
                return self.ids[index], self.splits[index]
        return None


def cross_overlap(train_rows, eval_rows, examples=20):
    """Streaming train-vs-eval check: counts of exact, skeleton and near (char 5-gram Jaccard) collisions.

    Only the eval rows are held in memory, so a large train stream is fine. A train row is counted once per kind.
    Returns `{"exact": n, "skeleton": n, "near": n, "examples": {...}}`; the counts are train rows that collide.
    """
    eval_rows = list(eval_rows)
    exact_ids, skel_ids = {}, {}
    for row in eval_rows:
        call = row["call"]
        exact_ids.setdefault(exact_key(call), row["id"])
        if call["kind"] == "shell":
            skel_ids.setdefault(skeleton(call), row["id"])
    near = NearIndex((row, "") for row in eval_rows)
    counts = {"exact": 0, "skeleton": 0, "near": 0}
    found = {"exact": [], "skeleton": [], "near": []}

    def note(kind, train_id, eval_id):
        counts[kind] += 1
        if len(found[kind]) < examples:
            found[kind].append([train_id, eval_id])

    for row in train_rows:
        call = row["call"]
        hit = exact_ids.get(exact_key(call))
        if hit:
            note("exact", row["id"], hit)
        if call["kind"] == "shell":
            hit = skel_ids.get(skeleton(call))
            if hit:
                note("skeleton", row["id"], hit)
        hit_near = near.find(call)
        if hit_near:
            note("near", row["id"], hit_near[0])
    counts["examples"] = found
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--train", nargs="+", type=Path, required=True)
    ap.add_argument("--test", nargs="+", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--drop-out", type=Path, help="write train rows that collide with no test row")
    args = ap.parse_args(argv)
    report, drop = build_report(args.train, args.test)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for name in ("train_test", "within_train"):
        counts = report["counts"][name]
        print(f"{name}: " + " ".join(f"{kind} groups={n['groups']} rows={n['rows']}" for kind, n in counts.items()))
    if args.drop_out:
        args.drop_out.parent.mkdir(parents=True, exist_ok=True)
        kept = 0
        with args.drop_out.open("w", encoding="utf-8") as handle:
            for row in _iter_rows(args.train):
                if row["id"] not in drop:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                    kept += 1
        print(f"drop_out: kept {kept} of {report['train_rows']} train rows")
    print(f"report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
