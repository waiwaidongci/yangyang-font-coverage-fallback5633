from pathlib import Path
import json
import unittest
from unittest.mock import patch

from service import policy


class FontFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "fixtures" / "inputs.json"
        cls.fixture = json.loads(path.read_text(encoding="utf-8"))
        cls.rows = [policy.validate(row) for row in cls.fixture["rows"][:-1]]

    def license(self, rows=None, **changes):
        request = policy.query(self.fixture["query"] | changes)
        return policy.decide(self.rows if rows is None else rows, request)

    def test_cheapest_complete_manifest_wins(self):
        actual = self.license()
        self.assertEqual(actual["license_plan"], "complete")
        self.assertEqual(actual["quoted_cents"], 4500)
        self.assertEqual(actual["used"], ["north-sans-global"])

    def test_suspended_primary_face_recomputes_chain(self):
        actual = self.license(self.rows[1:])
        self.assertEqual(actual["quoted_cents"], 5100)
        self.assertEqual(actual["chain"][0]["assigned"], ["U+0041", "U+00C9"])
        self.assertEqual(actual["chain"][1]["assigned"], ["U+77F3"])

    def test_incomplete_chain_lists_codepoint_gaps(self):
        actual = self.license(self.rows[1:], max_faces=1)
        self.assertEqual(actual["license_plan"], "partial")
        self.assertEqual(actual["missing"], ["U+77F3"])

    def test_chain_total_stays_inside_budget(self):
        actual = self.license(self.rows[1:], budget_cents=4800)
        self.assertEqual(actual["license_plan"], "partial")
        self.assertEqual(actual["quoted_cents"], 3000)

    def test_digital_embedding_cannot_use_preview_license(self):
        self.assertEqual(self.license([self.rows[3]])["used"], [])
        self.assertEqual(self.license([self.rows[3]], use="print")["used"], ["reference-block-demo"])

    def test_regional_license_does_not_cover_other_markets(self):
        self.assertEqual(self.license(self.rows[1:], market="ca")["missing"], ["U+77F3"])

    def test_scope_cannot_switch_to_unlisted_weight(self):
        self.assertEqual(self.license(self.rows[1:], weight=500)["missing"], ["U+77F3"])

    def test_embeddable_right_at_expiry_boundary(self):
        self.assertEqual(self.license(as_of="2027-02-01")["license_plan"], "complete")
        self.assertEqual(self.license(as_of="2027-02-02")["license_plan"], "partial")

    def test_composed_and_decomposed_input_have_distinct_requirements(self):
        result = self.license(text="AÉ\nE\u0301石")
        self.assertEqual(result["missing"], ["U+0301"])

    def test_rejects_invalid_unicode_interval(self):
        with self.assertRaisesRegex(ValueError, "surrogate-crossing"):
            policy.validate(self.fixture["rows"][-1])

    def test_oversized_search_requests_manual_review(self):
        with patch.object(policy, "STATE_LIMIT", 1):
            actual = self.license()
        self.assertEqual(actual["license_plan"], "manual_review")
        self.assertIsNone(actual["quoted_cents"])
