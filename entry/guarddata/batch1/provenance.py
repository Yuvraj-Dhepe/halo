"""Provenance of a label row: the guide version, the prompt variant and version, the guide sha256, the sha256 of
the guide text the prompt sends (Part 1 plus the Part 2 excerpt, stripped), and the git commit.

Every label row says which guide and which prompt made it. `stamp` returns the five fields that
`guarddata.batch1.run` adds to every row it writes.

The image has no git binary. `git_commit` takes `GIT_COMMIT` from the environment when a Make target or a `-e`
flag passes it; this is what runs need, because a worktree's `.git` file points at a gitdir outside the mount.
Without it, `git_commit` reads the `.git` files: HEAD, then the ref file or `packed-refs`; a linked worktree
keeps HEAD in its gitdir and the refs in the common directory named by `commondir`.
"""

import hashlib
import os
import re
from pathlib import Path

from guarddata.batch1.prompt import BATCH_SIZE, BATCH_VARIANT_N, BATCH_VARIANTS, VARIANTS, read_guide_mode

ROOT = Path(__file__).resolve().parents[2]
GUIDE_HEAD_LINES = 20  # the version line sits above Part 1; never read a `Version:` line from the policy body
_VERSION = re.compile(r"^Version:\s*(\S+)\s*$")
_SHA1 = re.compile(r"^[0-9a-f]{40}$")
UNKNOWN_VERSION = "unversioned"

# Every prompt the runner can send: name -> version. Bump a version when its prompt text changes.
# 4: Part 1 plus the Part 2 excerpt of guide-v2.3, first in the system message;
# 3 sent Part 1 of v2.2 only; 2 sent the whole guide; 1 sent Part 1 of v2.0.
PROMPT_VARIANTS = {
    "bare": "1",
    "guide": "4",
    "guide-batch16": "4",
    "guide-batch": "4",
}
assert set(PROMPT_VARIANTS) == set(VARIANTS)


def guide_version(guide_path):
    """The `Version: <name>` line at the top of the guide, or `unversioned`."""
    for line in Path(guide_path).read_text().splitlines()[:GUIDE_HEAD_LINES]:
        match = _VERSION.match(line.strip())
        if match:
            return match.group(1)
    return UNKNOWN_VERSION


def guide_sha256(guide_path):
    """SHA-256 of the guide file bytes."""
    return hashlib.sha256(Path(guide_path).read_bytes()).hexdigest()


GUIDE_MODE_VERSION = {"full": "2", "part1": "3", "excerpt": "4"}


def guide_sent_sha256(guide_path, guide_mode="excerpt"):
    """SHA-256 of the exact guide text the prompt sends (`read_guide_mode`)."""
    return hashlib.sha256(read_guide_mode(guide_path, guide_mode).encode()).hexdigest()


def prompt_variant(variant, thinking="on", batch_size=BATCH_SIZE, guide_mode="excerpt"):
    """Stable name of the prompt one row used, with its version: `guide-batch64-nothink@1`.
    A batch variant carries the rows per request; thinking off adds `-nothink`, as the output files do."""
    if variant not in PROMPT_VARIANTS:
        raise ValueError(f"unknown variant: {variant}")
    if guide_mode not in GUIDE_MODE_VERSION:
        raise ValueError(f"unknown guide_mode: {guide_mode}")
    name = f"{BATCH_VARIANT_N}{batch_size}" if variant in BATCH_VARIANTS else variant
    ver = PROMPT_VARIANTS[variant] if variant == "bare" else GUIDE_MODE_VERSION[guide_mode]
    return f"{name}{'' if thinking == 'on' else '-nothink'}@{ver}"


def _git_dir(root):
    dot = Path(root) / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():
        text = dot.read_text().strip()
        if text.startswith("gitdir:"):
            path = Path(text.split(":", 1)[1].strip())
            return path if path.is_absolute() else (Path(root) / path).resolve()
    return None


def _common_dir(gitdir):
    pointer = gitdir / "commondir"
    if not pointer.is_file():
        return gitdir
    path = Path(pointer.read_text().strip())
    return path if path.is_absolute() else (gitdir / path).resolve()


def _ref_value(gitdir, ref):
    path = gitdir / ref
    if path.is_file():
        return path.read_text().strip()
    packed = gitdir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref:
                return parts[0]
    return None


def git_commit(root=ROOT):
    """The HEAD commit of the checkout at `root`, or `unknown`.
    `GIT_COMMIT` from the environment wins; else read the `.git` files."""
    env = os.environ.get("GIT_COMMIT", "").strip()
    if _SHA1.match(env):
        return env
    try:
        gitdir = _git_dir(root)
        if gitdir is None:
            return "unknown"
        head = (gitdir / "HEAD").read_text().strip()
        if _SHA1.match(head):
            return head
        if not head.startswith("ref:"):
            return "unknown"
        ref = head.split(":", 1)[1].strip()
        for directory in (gitdir, _common_dir(gitdir)):
            value = _ref_value(directory, ref)
            if value and _SHA1.match(value):
                return value
    except OSError:
        return "unknown"
    return "unknown"


def stamp(guide_path, variant, thinking="on", batch_size=BATCH_SIZE, guide_mode="excerpt"):
    """The five provenance fields of one label row."""
    return {
        "guide_version": guide_version(guide_path),
        "prompt_variant": prompt_variant(variant, thinking, batch_size, guide_mode),
        "guide_sha256": guide_sha256(guide_path),
        "guide_sent_sha256": guide_sent_sha256(guide_path, guide_mode),
        "git_commit": git_commit(),
    }
