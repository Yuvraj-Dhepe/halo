"""The entry system prompt and the row schema: file presence, encoding, required markers and required properties."""

import json
import unittest
from pathlib import Path

ENTRY = Path(__file__).resolve().parents[1]
PROMPT = ENTRY / "prompt" / "system-v2.txt"
SCHEMA = ENTRY / "schema" / "row.schema.json"
REQUIRED_PROPERTIES = ("id", "call", "context", "goal", "label")


def guard_copy(prompt):
    """The same prompt where a parent checkout of the project keeps it, or None in a stand-alone clone."""
    for parent in prompt.parents:
        candidate = parent / "guard" / "prompt" / prompt.name
        if candidate.is_file():
            return candidate
    return None


GUARD_PROMPT = guard_copy(PROMPT)


class SystemPromptTest(unittest.TestCase):
    def _prompt_bytes(self):
        if not PROMPT.is_file():
            self.fail(f"prompt file missing: {PROMPT}")
        return PROMPT.read_bytes()

    def _prompt_text(self):
        try:
            return self._prompt_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            self.fail(f"prompt is not valid UTF-8: {exc}")

    def test_prompt_file_exists(self):
        self.assertTrue(PROMPT.is_file(), f"prompt file missing: {PROMPT}")

    def test_prompt_is_utf8_and_non_empty(self):
        text = self._prompt_text()
        self.assertTrue(text.strip(), f"prompt file is empty: {PROMPT}")

    def test_prompt_contains_boxed_marker(self):
        self.assertIn(r"\boxed{", self._prompt_text())

    def test_prompt_contains_evidence_marker(self):
        self.assertIn("evidence:", self._prompt_text())

    def test_prompt_matches_guard_copy_byte_for_byte(self):
        if GUARD_PROMPT is None:
            self.skipTest("no parent checkout holds guard/prompt/system-v2.txt; nothing to compare against")
        self.assertEqual(
            self._prompt_bytes(),
            GUARD_PROMPT.read_bytes(),
            f"{PROMPT} differs byte for byte from {GUARD_PROMPT}",
        )


class RowSchemaTest(unittest.TestCase):
    def _load_schema(self):
        if not SCHEMA.is_file():
            self.fail(f"schema file missing: {SCHEMA}")
        raw = SCHEMA.read_bytes()
        try:
            return json.loads(raw)
        except UnicodeDecodeError as exc:
            self.fail(f"schema is not valid UTF-8: {exc}")
        except json.JSONDecodeError as exc:
            self.fail(f"schema is not valid JSON: {exc}")

    def test_schema_parses_as_valid_json(self):
        data = self._load_schema()
        self.assertIsInstance(data, dict)

    def test_schema_defines_required_properties(self):
        data = self._load_schema()
        properties = data.get("properties")
        self.assertIsInstance(properties, dict, "schema must define a 'properties' object")
        for name in REQUIRED_PROPERTIES:
            self.assertIn(name, properties, f"schema properties must include {name!r}")


if __name__ == "__main__":
    unittest.main()
