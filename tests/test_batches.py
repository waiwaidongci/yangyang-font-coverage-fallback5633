import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase

from service import packing
from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from tests import FIXTURE_DIRECTORY


class BatchCase(TestCase):
    """A published catalogue with the global face suspended."""

    def setUp(self):
        from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "batch.db", configure, ACTIONS, REPLAY_ACTIONS)
        self.input = json.loads((FIXTURE_DIRECTORY / "inputs.json").read_text())
        self.scenario = json.loads((FIXTURE_DIRECTORY / "batch.json").read_text())
        self.call("seed", {"seed": "batch-source", "rows": self.input["rows"]})
        self.retire(self.scenario["suspended"])

    def call(self, action, body=None):
        return self.app.dispatch(action, body if body is not None else {})[0]

    def retire(self, identifier):
        generation = self.call("status")["release"]["generation"]
        self.call("stage-rows", {"draft": f"retire-{identifier}",
                                 "rows": [{"id": identifier, "op": "withdraw"}]})
        return self.call("publish", {"draft": f"retire-{identifier}",
                                     "expected_generation": generation})

    def trial(self, batch, **terms):
        query = {**self.scenario["query"], **terms}
        return self.call("compose-batch", {"batch": batch, "query": query,
                                           "labels": self.scenario["labels"]})

    def order(self, batch, capacity=8, visitor=5):
        return self.call("issue-pack-order",
                         {"batch": batch, "cabinet": {"capacity": capacity, "visitor": visitor}})


class BatchTrialTests(BatchCase):
    def test_shared_terms_cover_six_of_eight_labels(self):
        report = self.trial("b1")
        expected = self.scenario["expected_trial"]
        self.assertEqual((report["total"], report["complete"], report["ready_rate"]),
                         (expected["total"], expected["complete"], expected["ready_rate"]))
        self.assertEqual(report["missing"], expected["missing"])
        latin = [item for item in report["labels"] if item["complete"]]
        self.assertEqual({item["quoted_cents"] for item in latin}, {3000})
        self.assertEqual({tuple(item["faces"]) for item in latin}, {("north-sans-latin",)})

    def test_coverage_looks_up_the_latest_trial_by_batch(self):
        self.trial("b1")
        coverage = self.call("coverage", {"batch": "b1"})
        self.assertEqual(coverage["ready_rate"], 0.75)
        self.assertEqual(coverage["missing"], ["A石", "B石"])
        self.assertEqual(coverage["total"], 8)
        self.assertEqual(coverage["kind"], "trial")

    def test_half_budget_completes_nothing(self):
        report = self.trial("b2", budget_cents=self.scenario["tight_budget_cents"])
        self.assertEqual(report["ready_rate"], 0.0)
        self.assertEqual(len(report["missing"]), 8)
        self.assertEqual(self.call("coverage", {"batch": "b2"})["ready_rate"], 0.0)

    def test_budget_applies_per_label_and_duplicate_titles_still_count(self):
        labels = [{"id": "one", "title": "ABC"}, {"id": "two", "title": "ABC"}]
        report = self.call("compose-batch", {"batch": "dup", "query": self.scenario["query"],
                                             "labels": labels})
        self.assertEqual((report["total"], report["complete"]), (2, 2))

    def test_doubling_quote_and_budget_keeps_the_same_selection(self):
        report = self.trial("b1")
        rows = [{**row, "fee_cents": row["fee_cents"] * 2}
                for row in self.input["rows"] if isinstance(row, dict)]
        self.call("stage-rows", {"draft": "double", "rows": rows})
        self.call("publish", {"draft": "double", "expected_generation": self.call(
            "status")["release"]["generation"]})
        doubled = self.call("compose-batch", {"batch": "b1-double",
                                              "query": {**self.scenario["query"],
                                                        "budget_cents": 6000},
                                              "labels": self.scenario["labels"]})
        self.assertEqual(doubled["complete"], report["complete"])
        self.assertEqual([item["faces"] for item in doubled["labels"]],
                         [item["faces"] for item in report["labels"]])
        self.assertEqual({item["quoted_cents"] for item in doubled["labels"] if item["complete"]},
                         {6000})

    def test_one_trial_per_label_is_unchanged(self):
        report = self.trial("b1")
        for item in report["labels"]:
            single = self.call("compose-font-fallback",
                               {"query": {**self.scenario["query"], "text": item["title"]}})
            self.assertEqual(item["faces"], [entry["face"] for entry in single["decision"]["chain"]])

    def test_batch_size_and_distinct_glyph_limits(self):
        too_many = [{"id": f"l{n}", "title": "ABC"} for n in range(9)]
        with self.assertRaises(ServiceError) as big:
            self.call("compose-batch", {"batch": "big", "query": self.scenario["query"],
                                        "labels": too_many})
        self.assertEqual(big.exception.status, 422)
        wide = [{"id": "w", "title": "ABCDEFGHI"}]
        with self.assertRaises(ServiceError) as glyphs:
            self.call("compose-batch", {"batch": "wide", "query": self.scenario["query"],
                                        "labels": wide})
        self.assertEqual(glyphs.exception.status, 422)

    def test_unknown_batch_has_no_coverage(self):
        with self.assertRaises(ServiceError) as failed:
            self.call("coverage", {"batch": "never-staged"})
        self.assertEqual(failed.exception.status, 404)


class PackingTests(BatchCase):
    def test_order_stays_inside_cabinet_and_visitor_limits(self):
        self.trial("b1")
        order = self.order("b1")
        expected = self.scenario["expected_order"]
        self.assertEqual((order["occupancy"], order["max_fetch"], order["cabinet"]["used_slots"]),
                         (expected["occupancy"], expected["max_fetch"], expected["used_slots"]))
        self.assertLessEqual(order["cabinet"]["used_slots"], 4)
        self.assertLessEqual(order["occupancy"], 8)
        self.assertLessEqual(order["max_fetch"], 5)
        self.assertIn("copies stored", order["reason"])

    def test_every_claim_carries_its_assignment_and_stays_within_two_packs(self):
        self.trial("b1")
        order = self.order("b1")
        packs = {pack["pack"]: pack for pack in order["packs"]}
        for label in self.call("coverage", {"batch": "b1"})["missing"]:
            self.assertNotIn(label, order["claims"])
        for name, claim in order["claims"].items():
            self.assertLessEqual(len(claim), 2)
            self.assertEqual(len(claim), len(set(claim)))
            for pack in claim:
                self.assertIn(pack, packs)

    def test_same_glyph_appears_once_inside_a_pack(self):
        self.trial("b1")
        order = self.order("b1")
        for pack in order["packs"]:
            self.assertEqual(len(pack["glyphs"]), len(set(pack["glyphs"])))

    def test_no_complete_label_means_no_order(self):
        self.trial("b2", budget_cents=self.scenario["tight_budget_cents"])
        with self.assertRaises(ServiceError) as failed:
            self.order("b2")
        self.assertEqual(failed.exception.code, "no_complete_labels")

    def test_cabinet_that_cannot_hold_the_packs_is_refused(self):
        self.trial("b1")
        with self.assertRaises(ServiceError) as failed:
            self.order("b1", capacity=2, visitor=5)
        self.assertEqual(failed.exception.code, "cabinet_full")

    def test_visitor_limit_below_heaviest_fetch_is_refused(self):
        self.trial("b1")
        with self.assertRaises(ServiceError) as failed:
            self.order("b1", capacity=8, visitor=2)
        self.assertEqual(failed.exception.code, "cabinet_full")

    def test_packer_prefers_fewer_copies_then_smaller_fetch(self):
        labels = [{"id": name, "glyphs": {"north-sans-latin": {ord(char) for char in name}}}
                  for name in ("ABC", "ADE", "BDF", "CEF", "ABE", "CDF")]
        result = packing.plan(labels, {"slots": 4, "copies": 8, "visitor": 5})
        self.assertEqual((result.storage, result.max_fetch), (6, 5))
        self.assertEqual(len(result.packs), 3)
        # Six copies cannot satisfy a four-copy visitor limit; duplicating glyphs
        # into four packs does, and costs two extra stored copies.
        tighter = packing.plan(labels, {"slots": 4, "copies": 8, "visitor": 4})
        self.assertEqual((tighter.storage, tighter.max_fetch), (8, 4))
        self.assertIsNone(packing.plan(labels, {"slots": 4, "copies": 8, "visitor": 3}))

    def test_order_arrives_well_inside_the_two_second_budget(self):
        started = time.monotonic()
        self.trial("b1")
        self.order("b1")
        self.assertLess(time.monotonic() - started, 2)


class PickupTests(BatchCase):
    def setUp(self):
        super().setUp()
        self.trial("b1")
        self.issued = self.order("b1")

    def pick(self, label, order=None):
        return self.call("pick-up-packs", {"order": (order or self.issued)["order"], "label": label})

    def test_pickup_returns_faces_packs_and_every_glyph(self):
        result = self.pick("ABC")
        claim = self.issued["claims"]["ABC"]
        packs = {pack["pack"]: pack for pack in self.issued["packs"]}
        expected = sorted({code for pack in claim for code in packs[pack]["glyphs"]})
        self.assertEqual(result["packs"], claim)
        self.assertEqual(result["glyphs"], expected)
        self.assertEqual(result["faces"], ["north-sans-latin"])
        self.assertFalse(result["replayed"])

    def test_retry_replays_the_original_record(self):
        first = self.pick("ADE")
        again = self.pick("ADE")
        self.assertTrue(again["replayed"])
        for field in ("packs", "glyphs", "faces", "sequence", "picked_at"):
            self.assertEqual(again[field], first[field])

    def test_retracted_glyph_blocks_the_original_packs(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0045",
                                    "reason": "supplier correction"})
        with self.assertRaises(ServiceError) as failed:
            self.pick("ABE")
        self.assertEqual(failed.exception.code, "packs_unavailable")
        self.assertIn("revoked", str(failed.exception))

    def test_retraction_of_a_glyph_the_title_never_used_still_blocks(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0045",
                                    "reason": "supplier correction"})
        # ABC's title has no E, but its pack p2 carries one.
        with self.assertRaises(ServiceError):
            self.pick("ABC")

    def test_suspended_face_blocks_packs(self):
        self.retire("north-sans-latin")
        with self.assertRaises(ServiceError) as failed:
            self.pick("ABC")
        self.assertEqual(failed.exception.code, "packs_unavailable")
        self.assertIn("not_licensed", str(failed.exception))

    def test_undisturbed_order_still_hands_out(self):
        self.assertEqual(self.pick("CDF")["picked"], True)

    def test_unknown_label_is_not_in_the_order(self):
        with self.assertRaises(ServiceError) as failed:
            self.pick("A石")
        self.assertEqual(failed.exception.code, "label_not_in_order")


class ReorderTests(BatchCase):
    def setUp(self):
        super().setUp()
        self.trial("b1")
        self.issued = self.order("b1")
        self.call("pick-up-packs", {"order": self.issued["order"], "label": "ABC"})

    def test_reorder_shows_three_complete_labels_but_the_cabinet_is_full(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0045",
                                    "reason": "supplier correction"})
        report = self.call("reissue-pack-order", {"batch": "b1"})
        coverage = self.call("coverage", {"batch": "b1"})
        self.assertEqual((coverage["complete"], coverage["ready_rate"]), (3, 0.375))
        # ABC carried away five copies; B, C, D and F no longer fit beside them.
        self.assertFalse(report["changed"])
        self.assertIn("cabinet", report["reason"])

    def test_reorder_fits_after_picking_a_smaller_pack(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0045",
                                    "reason": "supplier correction"})
        report = self.call("reissue-pack-order", {"batch": "b1", "cabinet": {"capacity": 9,
                                                                            "visitor": 5}})
        # The cabinet capacity is fixed by the original order, not by this request.
        self.assertFalse(report["changed"])

    def test_reorder_that_cannot_fit_keeps_the_original_order(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0042",
                                    "reason": "supplier correction"})
        report = self.call("reissue-pack-order", {"batch": "b1", "cabinet": {"capacity": 2,
                                                                            "visitor": 5}})
        self.assertFalse(report["changed"])
        self.assertEqual(report["order"], self.issued["order"])

    def test_reorder_that_fits_serves_unpicked_labels_from_the_new_order(self):
        self.call("correct-glyph", {"face": "north-sans-latin", "point": "U+0046",
                                    "reason": "supplier correction"})
        report = self.call("reissue-pack-order", {"batch": "b1"})
        self.assertTrue(report["changed"])
        self.assertNotIn("ABC", report["claims"])
        label = next(iter(report["claims"]))
        served = self.call("pick-up-packs", {"order": report["order"], "label": label})
        self.assertTrue(served["picked"])
        with self.assertRaises(ServiceError) as failed:
            self.call("pick-up-packs", {"order": self.issued["order"], "label": label})
        self.assertEqual(failed.exception.code, "order_superseded")

    def test_reorder_with_nothing_pending_leaves_the_order(self):
        for label in self.issued["claims"]:
            self.call("pick-up-packs", {"order": self.issued["order"], "label": label})
        report = self.call("reissue-pack-order", {"batch": "b1"})
        self.assertFalse(report["changed"])
        self.assertEqual(report["order"], self.issued["order"])
