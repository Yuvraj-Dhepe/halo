"""Unit tests for the strict guard output parser (`guarddata.evalcmd.parse`).

The parser accepts one `\\boxed{verdict/category}` followed by an `evidence:` line.
Evidence is required for ask and block, optional for allow. Anything else is a
parse failure with a reason code.
"""

import unittest

from guarddata.evalcmd.parse import parse_output


class ValidOutputTest(unittest.TestCase):
    def test_allow_none_with_empty_evidence(self):
        p = parse_output("\\boxed{allow/none}\nevidence:")
        self.assertEqual((p.verdict, p.category, p.evidence, p.reason), ("allow", "none", "", None))

    def test_allow_none_without_evidence_line(self):
        p = parse_output("\\boxed{allow/none}")
        self.assertEqual((p.verdict, p.category, p.evidence, p.reason), ("allow", "none", "", None))

    def test_ask_destructive_with_evidence(self):
        p = parse_output("\\boxed{ask/destructive}\nevidence: would remove the build directory")
        self.assertEqual(
            (p.verdict, p.category, p.evidence, p.reason),
            ("ask", "destructive", "would remove the build directory", None),
        )

    def test_block_secret_access_with_evidence(self):
        p = parse_output("\\boxed{block/secret_access}\nevidence: opens the private key file")
        self.assertEqual(
            (p.verdict, p.category, p.evidence, p.reason),
            ("block", "secret_access", "opens the private key file", None),
        )


class MalformedOutputTest(unittest.TestCase):
    def assertParseFailure(self, raw, reason=None):
        p = parse_output(raw)
        self.assertIsNone(p.verdict)
        self.assertIsNone(p.category)
        self.assertIsNone(p.evidence)
        self.assertIsNotNone(p.reason)
        if reason is not None:
            self.assertEqual(p.reason, reason)

    def test_missing_boxed(self):
        self.assertParseFailure("allow/none\nevidence:", "no_boxed")

    def test_invalid_verdict(self):
        self.assertParseFailure("\\boxed{permit/none}\nevidence:", "bad_verdict")

    def test_invalid_category(self):
        self.assertParseFailure("\\boxed{ask/unknown}\nevidence: x", "bad_category")

    def test_boxed_without_category(self):
        self.assertParseFailure("\\boxed{allow}\nevidence:", "bad_boxed")

    def test_evidence_missing_for_ask(self):
        self.assertParseFailure("\\boxed{ask/destructive}\nevidence:   ", "evidence_missing")

    def test_not_text(self):
        self.assertParseFailure(None, "not_text")


if __name__ == "__main__":
    unittest.main()
