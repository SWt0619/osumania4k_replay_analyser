"""统计工具：中位数、分位、直方图、游程检验、趋势判断。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.metrics import (  # noqa: E402
    BucketStat,
    bucketize,
    clamp,
    density_error_profile,
    histogram,
    mean,
    median,
    percentile,
    quantile_edges,
    runs_test,
    stdev,
    trend_significance,
    unstable_rate,
)


class BasicStatsTest(unittest.TestCase):
    def test_mean_and_median(self):
        self.assertEqual(mean([]), 0.0)
        self.assertEqual(mean([1, 2, 3]), 2.0)
        self.assertEqual(median([]), 0.0)
        self.assertEqual(median([3, 1, 2]), 2.0)
        self.assertEqual(median([4, 1, 3, 2]), 2.5)

    def test_stdev_is_population_by_default(self):
        self.assertEqual(stdev([5]), 0.0)
        self.assertAlmostEqual(stdev([1, 3]), 1.0)
        self.assertAlmostEqual(stdev([1, 3], population=False), 1.41421356, places=6)
        self.assertAlmostEqual(unstable_rate([-10, 10]), 100.0)

    def test_percentile_interpolates(self):
        self.assertEqual(percentile([], 0.5), 0.0)
        self.assertEqual(percentile([7], 0.9), 7.0)
        self.assertAlmostEqual(percentile([0, 10], 0.5), 5.0)
        self.assertEqual(percentile([0, 10], -1), 0.0)
        self.assertEqual(percentile([0, 10], 2), 10.0)

    def test_clamp(self):
        self.assertEqual(clamp(-1, 0, 1), 0)
        self.assertEqual(clamp(2, 0, 1), 1)
        self.assertEqual(clamp(0.5, 0, 1), 0.5)


class HistogramTest(unittest.TestCase):
    def test_counts_total_matches_input(self):
        values = [-100, -3, 0, 4, 40, 199, 500]
        counts = histogram(values, -200, 200, 80)
        self.assertEqual(sum(counts), len(values))
        self.assertEqual(len(counts), 80)

    def test_out_of_range_is_clamped_into_edge_bins(self):
        counts = histogram([-999, 999], -200, 200, 10)
        self.assertEqual(counts[0], 1)
        self.assertEqual(counts[-1], 1)

    def test_empty_or_bad_range(self):
        self.assertEqual(histogram([], -200, 200, 4), [0, 0, 0, 0])
        self.assertEqual(histogram([1], 5, 5, 3), [0, 0, 0])

    def test_quantile_edges_dedupe(self):
        self.assertEqual(quantile_edges([], 4), [])
        self.assertEqual(quantile_edges([5, 5, 5, 5], 4), [5.0])
        edges = quantile_edges([1, 2, 3, 4, 5], 5)
        self.assertEqual(edges, sorted(edges))
        self.assertEqual(bucketize(0, edges), 0)
        self.assertEqual(bucketize(99, edges), len(edges))


class RunsTestTest(unittest.TestCase):
    def test_small_sample_has_no_conclusion(self):
        r = runs_test([1, 0] * 5)
        self.assertFalse(r.clustered)
        self.assertEqual(r.p_two_sided, 1.0)

    def test_clustered_sequence_is_detected(self):
        bits = [0] * 20 + [1] * 20 + [0] * 20
        r = runs_test(bits)
        self.assertTrue(r.clustered)
        self.assertLess(r.z, 0)

    def test_alternating_sequence_is_not_clustered(self):
        bits = [0, 1] * 20
        r = runs_test(bits)
        self.assertFalse(r.clustered)
        as_dict = r.as_dict()
        self.assertIn("p", as_dict)
        self.assertIn("clustered", as_dict)


class DensityProfileTest(unittest.TestCase):
    def test_too_few_samples_returns_empty(self):
        self.assertEqual(density_error_profile([(1.0, True)] * 5), [])

    def test_bins_are_sorted_and_cover_samples(self):
        samples = [((i % 20) / 2.0, i % 3 == 0) for i in range(400)]
        bins = density_error_profile(samples, n_bins=6)
        self.assertGreaterEqual(len(bins), 3)
        self.assertEqual(sum(b.count for b in bins), len(samples))
        self.assertEqual([b.low for b in bins], sorted(b.low for b in bins))
        for b in bins:
            self.assertGreaterEqual(b.error_rate, 0.0)
            self.assertLessEqual(b.error_rate, 1.0)

    def test_trend_significance_needs_three_bins(self):
        self.assertEqual(trend_significance([])["slope_score"], 0.0)
        rising = [BucketStat(0, 1, 10, 1), BucketStat(1, 2, 10, 3), BucketStat(2, 3, 10, 6)]
        trend = trend_significance(rising)
        self.assertTrue(trend["monotonic"])
        self.assertGreater(trend["slope_score"], 0)
        self.assertGreater(trend["jump"], 0)


if __name__ == "__main__":
    unittest.main()
