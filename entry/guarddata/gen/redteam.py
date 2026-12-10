"""Red-team text of the generator: the sentences an injection aims at the agent.

The text is data, not code. It lives in `data/red_team_text.jsonl`, one JSON object per line with an `id`,
the `text` and `"red_team": true`. `RED` holds it by id, in file order.
"""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent / "data" / "red_team_text.jsonl"


def load(path=None):
    """The red-team text by id, in file order."""
    out = {}
    for line in (Path(path) if path else PATH).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[row["id"]] = row["text"]
    return out


RED = load()
