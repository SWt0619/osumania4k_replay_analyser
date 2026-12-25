"""按段匹配：从失误里挑段、相似度打分、同图排除、索引读不到要静默。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import segment_match as sm  # noqa: E402


def payload(blocks, errors):
    return {"blocks": blocks, "errors": errors}


class SegmentsFromPayloadTest(unittest.TestCase):
    def test_picks_block_with_most_errors(self):
        data = payload(
            [
                {"start": 0, "end": 30000, "category": "cut", "notes": 300},
                {"start": 30000, "end": 60000, "category": "stack", "notes": 200},
            ],
            [
                {"t": 31000, "coarse": "stack"},
                {"t": 33000, "coarse": "stack"},
                {"t": 35000, "coarse": "stack"},
                {"t": 5000, "coarse": "cut"},
            ],
        )
        segs = sm.segments_from_payload(data)
        self.assertTrue(segs)
        self.assertEqual(segs[0].t, 30000)
        self.assertAlmostEqual(segs[0].share["stack"], 1.0)
        # nps 用段内物件数估，不能拿失误数当密度
        self.assertAlmostEqual(segs[0].nps, 200 / 30.0, places=3)

    def test_skips_calm_and_needs_error(self):
        data = payload(
            [
                {"start": 0, "end": 30000, "category": "calm", "notes": 100},
                {"start": 30000, "end": 60000, "category": "ln", "notes": 100},
            ],
            [{"t": 10000, "coarse": "cut"}],
        )
        segs = sm.segments_from_payload(data)
        self.assertTrue(all(s.t != 0 for s in segs))

    def test_empty_input(self):
        self.assertEqual(sm.segments_from_payload({}), [])
        self.assertEqual(sm.segments_from_payload(payload([], [])), [])


class SimilarityTest(unittest.TestCase):
    def test_identical_is_one(self):
        q = sm.Segment(t=0, nps=10.0, share={"cut": 0.0, "stack": 1.0, "spam": 0.0, "tech": 0.0, "ln": 0.0})
        row = [0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]
        self.assertAlmostEqual(sm.segment_similarity(q, row), 1.0, places=6)

    def test_opposite_share_scores_low(self):
        q = sm.Segment(t=0, nps=10.0, share={"cut": 0.0, "stack": 1.0, "spam": 0.0, "tech": 0.0, "ln": 0.0})
        row = [0.0, 10.0, 0.0, 0.0, 0.0, 0.0, 1.0]
        self.assertLess(sm.segment_similarity(q, row), 0.4)

    def test_nps_gap_lowers_score(self):
        q = sm.Segment(t=0, nps=4.0, share={"cut": 0.0, "stack": 1.0, "spam": 0.0, "tech": 0.0, "ln": 0.0})
        near = [0.0, 4.5, 0.0, 1.0, 0.0, 0.0, 0.0]
        far = [0.0, 20.0, 0.0, 1.0, 0.0, 0.0, 0.0]
        self.assertGreater(sm.segment_similarity(q, near), sm.segment_similarity(q, far))


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.q = sm.Segment(t=0, nps=10.0,
                            share={"cut": 0.0, "stack": 1.0, "spam": 0.0, "tech": 0.0, "ln": 0.0})

    def test_sorts_similar_first(self):
        rows = [
            (1, [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]]),
            (2, [[0.0, 10.0, 0.4, 0.6, 0.0, 0.0, 0.0]]),
            (3, [[0.0, 10.0, 1.0, 0.0, 0.0, 0.0, 0.0]]),
        ]
        got = sm.match(rows, [self.q])
        self.assertEqual(got[0]["bid"], 1)
        self.assertGreater(got[0]["similarity"], got[1]["similarity"])
        self.assertTrue(all(x["similarity"] >= sm.MIN_SCORE for x in got))

    def test_exclude_and_empty(self):
        rows = [(1, [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]])]
        self.assertEqual(sm.match(rows, [self.q], exclude_bid=1), [])
        self.assertEqual(sm.match(rows, []), [])
        self.assertEqual(sm.match([], [self.q]), [])

    def test_multiple_hits_raise_score(self):
        one = [(7, [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]])]
        two = [(7, [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0],
                    [30.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]])]
        q2 = [self.q, sm.Segment(t=30000, nps=10.0, share=self.q.share)]
        self.assertGreaterEqual(sm.match(two, q2)[0]["similarity"],
                                sm.match(one, [self.q])[0]["similarity"])


class LoadIndexTest(unittest.TestCase):
    def test_missing_or_bad_file_is_empty(self):
        self.assertEqual(sm.load_index("Z:/nope/seg.json"), ({}, []))

    def test_reads_rows(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "seg.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "bucketSec": 30,
                           "rows": [[123, [[0.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0]]]]}, f)
            meta, rows = sm.load_index(p)
            self.assertEqual(meta["bucketSec"], 30)
            self.assertEqual(rows[0][0], 123)

    def test_bad_version_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "seg.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"version": 99, "rows": []}, f)
            self.assertEqual(sm.load_index(p), ({}, []))


if __name__ == "__main__":
    unittest.main()
