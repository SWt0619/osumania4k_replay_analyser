"""锚度：两套判据、原始值公式、百分位换算与 vibro 判定。

锚度的坑集中在「层」上：16 分行里的 2 倍回按对叠是噪音、对切是主料，
两套判据必须各管一段。下面每条用例都锁一个具体的层。
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import anchor  # noqa: E402
from app.core.patterns import NoteContext  # noqa: E402

BEAT = 500.0          # 120 BPM
SIXTEENTH = 125.0     # 16 分行间隔


def ctx(index, time, column, row_gap=SIXTEENTH, beat=BEAT, chord_size=1,
        repeat_chord=False, row_overlap=0.0, is_trill=False):
    return NoteContext(
        index=index, time=time, column=column, density_1s=4.0, density_local=1,
        chord_size=chord_size, column_load=1, beat_length=beat, subdivision=0.25,
        is_stream=False, is_trill=is_trill, is_anchor=False, is_jack=False,
        row_gap=row_gap, repeat_chord=repeat_chord, row_overlap=row_overlap,
    )


class ChainStackTest(unittest.TestCase):
    """叠：16 分紧邻 + 1/8 层隔行回按。"""

    def test_sixteenth_neighbours_chain(self):
        items = [ctx(0, 0, 0), ctx(1, 125, 0), ctx(2, 250, 0)]
        self.assertEqual(anchor._chains(items, "stack"), [3])

    def test_two_row_gap_in_sixteenth_layer_is_not_stack(self):
        # 16 分行里「列1-别的-列1」是切图的锚，不能算进叠。
        # Go For It!! 的链均虚高到 3.37 就是这个漏判造成的。
        items = [ctx(0, 0, 0), ctx(1, 250, 0), ctx(2, 500, 0)]
        self.assertEqual(anchor._chains(items, "stack"), [])

    def test_two_row_gap_in_eighth_layer_is_stack(self):
        # 8 分行（row_gap = 0.5 拍）每行回同一列才是 8 分叠
        items = [ctx(0, 0, 0, row_gap=250.0), ctx(1, 500, 0, row_gap=250.0)]
        self.assertEqual(anchor._chains(items, "stack"), [2])

    def test_single_notes_never_form_chain(self):
        self.assertEqual(anchor._chains([ctx(0, 0, 0)], "stack"), [])


class ChainCutTest(unittest.TestCase):
    """切：只认 8 分回按，16 分紧邻整段剔除。"""

    def test_eighth_return_chains(self):
        # 16 分行里隔一行回同一列 → 切的锚
        items = [ctx(0, 0, 0), ctx(1, 250, 0), ctx(2, 500, 0)]
        self.assertEqual(anchor._chains(items, "cut"), [3])

    def test_sixteenth_neighbours_are_dropped(self):
        # 16 分紧邻是局部小叠，整段归叠管，不能进切的链
        items = [ctx(0, 0, 0), ctx(1, 125, 0), ctx(2, 250, 0)]
        self.assertEqual(anchor._chains(items, "cut"), [])

    def test_trill_does_not_chain(self):
        items = [ctx(0, 0, 0), ctx(1, 250, 0, is_trill=True)]
        self.assertEqual(anchor._chains(items, "cut"), [])

    def test_three_row_gap_is_too_wide(self):
        # 3 倍行间隔（1/4 层）是正常换列，不算锚
        items = [ctx(0, 0, 0), ctx(1, 375, 0)]
        self.assertEqual(anchor._chains(items, "cut"), [])


class BoostTest(unittest.TestCase):
    def test_boost_starts_at_four(self):
        self.assertEqual(anchor._boost(2), 1.0)
        self.assertEqual(anchor._boost(3), 1.0)
        self.assertAlmostEqual(anchor._boost(4), 1.05)
        self.assertAlmostEqual(anchor._boost(6), 1.15)

    def test_boost_caps_at_thirty_percent(self):
        self.assertAlmostEqual(anchor._boost(10), 1.30)
        self.assertAlmostEqual(anchor._boost(60), 1.30)


class MetricTest(unittest.TestCase):
    def test_stack_is_coverage_times_depth(self):
        # 一条 3 连、共 6 个音符：覆盖 3/6，链深 9/3-1 = 2
        self.assertAlmostEqual(anchor._metric([3], 6, "stack"), 100.0)

    def test_cut_counts_extra_repeats(self):
        # 一条 3 连、共 6 个音符：(3-1)/6
        self.assertAlmostEqual(anchor._metric([3], 6, "cut"), 100.0 * 2 / 6)

    def test_no_chain_is_zero(self):
        self.assertEqual(anchor._metric([], 100, "stack"), 0.0)
        self.assertEqual(anchor._metric([], 100, "cut"), 0.0)

    def test_long_chain_grows_but_scales_with_coverage(self):
        # 叠的原始值不封顶，靠参照集的分位表收拾长尾（真实图最高约 1.1 万）。
        # 这里锁的是「链深线性、覆盖率也参与」：一条 100 连吃掉全谱 = 1.3 × 99 × 100。
        short = anchor._metric([2] * 50, 100, "stack")
        long_one = anchor._metric([100], 100, "stack")
        self.assertGreater(long_one, short)
        self.assertAlmostEqual(long_one, 100 * 1.30 * 99)
        # 同样一条 100 连，放进 400 个音符的图里，原始值应该降到四分之一
        spread = anchor._metric([100], 400, "stack")
        self.assertAlmostEqual(spread, long_one / 4)


class ComputeTest(unittest.TestCase):
    DATA = {
        "stack": {"total": 1000, "median": 200.0, "cuts": [0.0, 100.0, 200.0, 400.0]},
        "cut": {"total": 100, "median": 50.0, "cuts": [0.0, 25.0, 50.0]},
    }

    def test_invalid_kind_returns_none(self):
        with mock.patch.object(anchor, "_data", return_value=self.DATA):
            self.assertIsNone(anchor.compute([ctx(0, 0, 0)], "tech"))
            self.assertIsNone(anchor.compute([], "stack"))

    def test_percentile_maps_to_rank(self):
        # 4 个音符，其中 3 个连成一条链 → 叠原始值很低 → 分位落在档位之间
        items = [ctx(0, 0, 0), ctx(1, 125, 0), ctx(2, 250, 0), ctx(3, 500, 1)]
        with mock.patch.object(anchor, "_data", return_value=self.DATA):
            out = anchor.compute(items, "stack")
        self.assertEqual(out["kind"], "stack")
        self.assertEqual(out["total"], 1000)
        self.assertGreaterEqual(out["score"], 0)
        self.assertLessEqual(out["score"], 100)
        self.assertGreaterEqual(out["rank"], 1)
        self.assertLessEqual(out["rank"], 1000)

    def test_reference_missing_is_reported_not_silent(self):
        # 数据缺失要和「键型不适用」区分开，否则用户以为自己的图有问题
        with mock.patch.object(anchor, "_data", return_value={}):
            out = anchor.compute([ctx(0, 0, 0)], "stack")
        self.assertIsNotNone(out)
        self.assertIsNone(out["score"])
        self.assertIn("error", out)

    def test_vibro_flagged_by_chain_length(self):
        # 同列连续 13 个：平均链长 ≥ 12
        items = [ctx(i, i * 60.0, 0, row_gap=60.0) for i in range(13)]
        with mock.patch.object(anchor, "_data", return_value=self.DATA):
            out = anchor.compute(items, "stack")
        self.assertTrue(out["vibro"])
        self.assertEqual(out["longest"], 13)

    def test_ordinary_chordjack_is_not_vibro(self):
        items = [ctx(i, i * 125.0, i % 4) for i in range(20)]
        with mock.patch.object(anchor, "_data", return_value=self.DATA):
            out = anchor.compute(items, "stack")
        self.assertFalse(out["vibro"])


class KindOfTest(unittest.TestCase):
    def test_only_stack_and_cut_count(self):
        self.assertEqual(anchor.kind_of([{"key": "stack", "share": 0.6}]), "stack")
        self.assertEqual(anchor.kind_of([{"key": "cut", "share": 0.7}]), "cut")
        self.assertEqual(anchor.kind_of([{"key": "tech", "share": 0.9}]), "")
        self.assertEqual(anchor.kind_of([{"key": "ln", "share": 0.9}]), "")

    def test_picks_dominant(self):
        share = [{"key": "stack", "share": 0.2}, {"key": "cut", "share": 0.6}]
        self.assertEqual(anchor.kind_of(share), "cut")

    def test_empty(self):
        self.assertEqual(anchor.kind_of([]), "")
        self.assertEqual(anchor.kind_of(None), "")


class ShippedDataTest(unittest.TestCase):
    """随包发布的参照数据：结构对不对、分位表够不够密。"""

    def test_reference_file_is_loadable(self):
        data = anchor._data()
        self.assertIn("stack", data)
        self.assertIn("cut", data)
        for kind in ("stack", "cut"):
            block = data[kind]
            self.assertGreater(block["total"], 0)
            self.assertGreater(block["median"], 0)
            # 分位表要够密：百分位是 bisect 出来的，太稀会一格跳太多
            self.assertGreaterEqual(len(block["cuts"]), 50)
            # 分位表必须单调，否则 bisect 给出乱的分位
            self.assertEqual(block["cuts"], sorted(block["cuts"]))
            # 参考图已经砍掉：不再随包发一堆用不上的曲目信息
            self.assertNotIn("samples", block)


if __name__ == "__main__":
    unittest.main()
