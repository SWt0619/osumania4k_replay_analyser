"""长条段的写法分类：三个分量、量纲拉平、mixed 判定。

名字与语义取 osu! wiki 的 style/LN release / density / coordination / mixed；
判定按官方定义的字面意思做，不照抄社区工具的权重（那套里「跨列重叠」
在几乎所有长条图上都接近 100%，会把整图一律判成 coordination）。
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import ln  # noqa: E402
from app.core.patterns import NoteContext  # noqa: E402

BEAT = 500.0      # 120 BPM，半拍 250ms，16 分音 125ms


def hold(index, time, column, end, beat=BEAT):
    return NoteContext(
        index=index, time=time, column=column, density_1s=4.0, density_local=1,
        chord_size=1, column_load=1, beat_length=beat, subdivision=0.25,
        is_stream=False, is_trill=False, is_anchor=False, is_jack=False,
        is_hold=True, hold_end=end,
    )


def tap(index, time, column, beat=BEAT):
    return NoteContext(
        index=index, time=time, column=column, density_1s=4.0, density_local=1,
        chord_size=1, column_load=1, beat_length=beat, subdivision=0.25,
        is_stream=False, is_trill=False, is_anchor=False, is_jack=False,
    )


class DensityTest(unittest.TestCase):
    def test_dense_heads_score_high(self):
        """长条头一个接一个、四列都被铺满。"""
        seg = [hold(i, i * 120.0, i % 4, i * 120.0 + 400) for i in range(8)]
        self.assertGreater(ln.density_score(seg), 0.8)

    def test_sparse_heads_score_low(self):
        seg = [hold(i, i * 2000.0, i % 4, i * 2000.0 + 300) for i in range(6)]
        self.assertLess(ln.density_score(seg), 0.3)

    def test_too_few_holds_is_zero(self):
        self.assertEqual(ln.density_score([hold(0, 0, 0, 1000)]), 0.0)


class ReleaseTest(unittest.TestCase):
    def test_staggered_tails_score_high(self):
        """同刻结束、起点不同：每根要分别卡松手。"""
        seg = [hold(0, 0, 0, 3000), hold(1, 1000, 1, 3000), hold(2, 2000, 2, 3000)]
        self.assertGreater(ln.release_score(seg), 0.4)

    def test_same_start_different_end_counts(self):
        seg = [hold(0, 0, 0, 1000), hold(1, 0, 1, 1500), hold(2, 0, 2, 2000)]
        self.assertGreater(ln.release_score(seg), 0.25)

    def test_plain_uniform_holds_score_low(self):
        # 头尾都齐、长度一样：松手时机完全统一
        seg = [hold(i, i * 500.0, i % 4, i * 500.0 + 400) for i in range(6)]
        self.assertLess(ln.release_score(seg), 0.15)


class CoordinationTest(unittest.TestCase):
    def test_hitting_taps_while_holding_many(self):
        """按住四根长条的同时还在打米，这才是官方说的 coordination。"""
        seg = [hold(i, 0, i, 2000) for i in range(4)]
        seg += [tap(10 + i, 250 + i * 250, i % 4) for i in range(6)]
        self.assertGreater(ln.coordination_score(seg), 0.8)

    def test_holding_many_without_taps_is_zero(self):
        # 只有长条、没有米可打：谈不上"边按边打"
        seg = [hold(i, 0, i, 2000) for i in range(4)]
        self.assertEqual(ln.coordination_score(seg), 0.0)

    def test_single_hold_with_taps_is_zero(self):
        # 只按住一根时打米，不算协调（那是普通的长条夹米）
        seg = [hold(0, 0, 0, 2000), tap(1, 500, 1), tap(2, 1000, 2), tap(3, 1500, 3)]
        self.assertEqual(ln.coordination_score(seg), 0.0)


class LabelTest(unittest.TestCase):
    def test_short_holds_are_mixed(self):
        self.assertEqual(ln.label_of([hold(0, 0, 0, 1000)]), "lnmixed")

    def test_long_map_with_few_holds_is_not_an_ln_map(self):
        """2553 音符的米图里只有 4 根四押长条——这种图玩家不会叫它长条图。

        实测 Saikoro 的同类图会算出「density 100%」，全因为那 4 根碰巧同刻起手。
        """
        seg = [hold(i, 0, i, 2000) for i in range(4)]
        seg += [tap(10 + i, i * 100.0, i % 4) for i in range(120)]
        self.assertEqual(ln.describe(seg), {})
        self.assertEqual(ln.label_of(seg), "lnmixed")

    def test_empty_is_mixed(self):
        self.assertEqual(ln.label_of([]), "lnmixed")

    def test_dominant_density(self):
        seg = [hold(i, i * 120.0, i % 4, i * 120.0 + 400) for i in range(8)]
        self.assertEqual(ln.label_of(seg), "lndensity")

    def test_dominant_release(self):
        seg = [hold(0, 0, 0, 3000), hold(1, 1000, 1, 3000), hold(2, 2000, 2, 3000)]
        self.assertEqual(ln.label_of(seg), "lnrelease")

    def test_dominant_coordination(self):
        seg = [hold(i, 0, i, 2000) for i in range(4)]
        seg += [tap(10 + i, 250 + i * 250, i % 4) for i in range(6)]
        self.assertEqual(ln.label_of(seg), "lncoordination")


class DescribeTest(unittest.TestCase):
    def test_shares_sum_to_hundred(self):
        seg = [hold(i, i * 120.0, i % 4, i * 120.0 + 400) for i in range(8)]
        d = ln.describe(seg)
        self.assertEqual(d["label"], "lndensity")
        self.assertAlmostEqual(d["release"] + d["density"] + d["coordination"], 100, delta=1)
        self.assertEqual(d["holds"], 8)

    def test_empty(self):
        self.assertEqual(ln.describe([]), {})


class RowTest(unittest.TestCase):
    """长条头按「行」统计：同刻起手算一行，不是一个 0ms 的间隔。"""

    def test_simultaneous_heads_are_one_row(self):
        seg = [hold(i, 0, i, 500) for i in range(4)]
        seg += [hold(10 + i, 500 + i * 500, i % 4, 800 + i * 500) for i in range(3)]
        self.assertEqual(len(ln._head_rows(seg)), 4)

    def test_simultaneous_heads_do_not_inflate_density(self):
        """四押起手按单个长条算会有三个 0ms 间隔，density 会虚高。"""
        seg = [hold(i, 0, i, 300) for i in range(4)]
        seg += [hold(10 + i, 1000 + i * 1000, i % 4, 1300 + i * 1000) for i in range(3)]
        # 按行看，头间隔都是 1 拍（> 半拍），连打比例为 0
        self.assertLess(ln.density_score(seg), 0.2)


class OverlayTest(unittest.TestCase):
    def test_counts_once_per_start_time(self):
        """同一时刻四根起手只记一次重叠，否则一根四押会让计数翻四倍。"""
        seg = [hold(i, 0, i, 1000) for i in range(4)]
        seg += [hold(10 + i, 500, (i + 1) % 4, 1500) for i in range(4)]
        self.assertEqual(ln.overlay_events(seg), 1)

    def test_head_to_tail_is_not_overlay(self):
        # 刚松手、同刻起手：不算重叠
        seg = [hold(0, 0, 0, 1000), hold(1, 1000, 1, 2000), hold(2, 2000, 2, 3000)]
        self.assertEqual(ln.overlay_events(seg), 0)

    def test_holding_four_beats_holding_two(self):
        taps = [tap(10 + i, i * 250.0, i % 4) for i in range(12)]
        two = [hold(0, 0, 0, 2000), hold(1, 0, 1, 2000)] + taps
        four = [hold(i, 0, i, 2000) for i in range(4)] + taps
        self.assertGreater(ln.coordination_score(four), ln.coordination_score(two))


if __name__ == "__main__":
    unittest.main()
