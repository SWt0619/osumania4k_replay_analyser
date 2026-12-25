"""长条 V1 / V2 判定：合并口径、头尾分判、尾窗口 1.5 倍、体中松手封顶。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import beatmap, match  # noqa: E402
from app.core.osr import PressEvent, ReleaseEvent  # noqa: E402
from tests import helpers  # noqa: E402


def run(objects, presses, releases, od=8.0):
    bm = beatmap.parse_osu_text(helpers.osu_text(objects, od=od))
    ps = [PressEvent(time=t, column=c) for t, c in presses]
    rs = [ReleaseEvent(time=t, column=c) for t, c in releases]
    return match.match_replay(bm, ps, rs)


class NoteModeTest(unittest.TestCase):
    def test_normal_note_same_in_both_modes(self):
        result = run([(1000, 0, None)], [(1000, 0)], [])
        n = result.notes[0]
        self.assertEqual(n.judgement, "perfect")
        self.assertEqual(n.judgement_v2, "perfect")
        self.assertEqual(n.head_judgement, "perfect")
        self.assertEqual(result.counts("v1"), result.counts("v2"))

    def test_accuracy_modes_differ_on_max(self):
        # V2 的满分是 305（MAX 比 300 多 5 分），所以普通音符上两套准确率会有细微差别
        result = run([(1000, 0, None), (2000, 1, None)],
                     [(1000, 0), (2100, 1)], [])
        self.assertAlmostEqual(result.accuracy("v1"), 66.6667, places=3)
        self.assertAlmostEqual(result.accuracy("v2"), 66.3934, places=3)


class HoldV1V2Test(unittest.TestCase):
    def test_head_and_tail_perfect(self):
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3000, 0)])
        n = result.notes[0]
        self.assertEqual(n.judgement, "perfect")
        self.assertEqual(n.head_judgement, "perfect")
        self.assertEqual(n.tail_judgement, "perfect")
        self.assertEqual(n.judgement_v2, "perfect")
        # V2 长条算两次判定
        self.assertEqual(sum(result.counts("v2").values()), 2)
        self.assertEqual(sum(result.counts("v1").values()), 1)

    def test_tail_window_is_one_and_a_half(self):
        # 尾偏 30ms：V1 合并后仍是 perfect（合并误差 30 ≤ 38.4），
        # V2 尾判按 1.5 倍窗口只能到 300（30 > 24）。
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3030, 0)])
        n = result.notes[0]
        self.assertEqual(n.judgement, "perfect")
        self.assertEqual(n.tail_judgement, "great")
        self.assertEqual(n.judgement_v2, "great")

    def test_tail_far_but_inside_window(self):
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3100, 0)])
        n = result.notes[0]
        self.assertEqual(n.judgement, "good")       # V1 合并口径
        self.assertEqual(n.tail_judgement, "good")  # V2 尾判 109.5ms 以内
        self.assertEqual(n.judgement_v2, "good")

    def test_classic_uses_stable_windows(self):
        # OD7：V2 的 PERFECT 是 17ms，stable 是 16ms；头偏 17ms 在 classic 掉到 300
        result = run([(1000, 0, None)], [(1017, 0)], [], od=7.0)
        n = result.notes[0]
        self.assertEqual(n.judged("v2"), "perfect")
        self.assertEqual(n.judged("classic"), "great")

    def test_classic_keeps_split_tail(self):
        # 尾偏 25ms：V2 的 1.5 倍 PERFECT 是 25.5，classic 是 24 → classic 掉到 300
        result = run([(1000, 0, 2000)], [(1000, 0)], [(2025, 0)], od=7.0)
        n = result.notes[0]
        self.assertEqual(n.tail_judgement, "perfect")
        self.assertEqual(n.tail_judgement_classic, "great")
        self.assertEqual(n.judgement_classic, "great")

    def test_body_break_keeps_first_release(self):
        # 官方第一次松手就结算尾判：1500 太早 → 尾判 MISS；
        # 按回来（2000）也不会重判，V1 合并口径封顶 200（stable 的 V1 分支是 200，
        # 封顶 50 的是 ScoreV2）
        result = run([(1000, 0, 3000)], [(1000, 0), (2000, 0)], [(1500, 0), (3000, 0)])
        n = result.notes[0]
        self.assertTrue(n.body_break)
        self.assertEqual(n.judgement, "good")
        self.assertEqual(n.tail_judgement, "miss")
        self.assertEqual(n.judgement_v2, "miss")
        self.assertFalse(n.dropped)                 # 按回来了就不算掉

    def test_body_break_caps_at_meh_when_legacy(self):
        # 回退开关：HOLD_TAIL_POLICY="last" 时恢复旧行为，尾判封顶 MEH
        import app.core.match as match_mod

        old = match_mod.HOLD_TAIL_POLICY
        match_mod.HOLD_TAIL_POLICY = "last"
        try:
            result = run([(1000, 0, 3000)], [(1000, 0), (2000, 0)], [(1500, 0), (3000, 0)])
        finally:
            match_mod.HOLD_TAIL_POLICY = old
        n = result.notes[0]
        self.assertEqual(n.tail_judgement, "meh")
        self.assertEqual(n.judgement_v2, "meh")

    def test_body_break_without_recover_is_miss(self):
        result = run([(1000, 0, 3000)], [(1000, 0)], [(1500, 0)])
        n = result.notes[0]
        self.assertTrue(n.body_break)
        self.assertEqual(n.judgement, "miss")
        self.assertEqual(n.tail_judgement, "miss")
        self.assertEqual(n.judgement_v2, "miss")
        self.assertTrue(n.dropped)

    def test_no_release_keeps_head_but_misses_tail(self):
        result = run([(1000, 0, 3000)], [(1000, 0)], [])
        n = result.notes[0]
        self.assertIsNone(n.release_delta)
        self.assertEqual(n.head_judgement, "perfect")
        self.assertEqual(n.judgement, "miss")
        self.assertEqual(n.tail_judgement, "miss")
        self.assertEqual(n.judgement_v2, "miss")
        self.assertEqual(n.tail_judgement_classic, "miss")

    def test_late_release_is_miss(self):
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3400, 0)])
        n = result.notes[0]
        self.assertEqual(n.judgement, "miss")
        self.assertEqual(n.tail_judgement, "miss")

    def test_combo_counts_hold_ticks(self):
        # 长条体中的 tick 也算连击（官方每 100ms 一个）：1000→3000 按住，tick 在
        # 1100..2900 共 19 个，加上物件本身是 20。V2 仅头尾各计一次连击。
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3000, 0)])
        self.assertEqual(result.max_combo("v1"), 20)
        self.assertEqual(result.max_combo("v2"), 2)

    def test_v2_accuracy_uses_two_units(self):
        # 一个 perfect 长条：V2 也是 100%，但判定单位是 2
        result = run([(1000, 0, 3000)], [(1000, 0)], [(3000, 0)])
        self.assertAlmostEqual(result.accuracy("v2"), 100.0, places=6)


class WindowTest(unittest.TestCase):
    def test_v2_perfect_window_changes_with_od(self):
        low = beatmap.judgement_windows(0.0, score_v2=True)["perfect"]
        high = beatmap.judgement_windows(10.0, score_v2=True)["perfect"]
        self.assertGreater(low, high)
        self.assertEqual(low, 22.0)    # 22.4 向下取整
        self.assertEqual(high, 13.0)   # 24.9 - 11 = 13.9 向下取整

    def test_v1_perfect_is_fixed(self):
        self.assertEqual(beatmap.judgement_windows(2.0)["perfect"], 16.0)
        self.assertEqual(beatmap.judgement_windows(9.5)["perfect"], 16.0)



class SectionAccuracyTest(unittest.TestCase):
    """分段表现必须和顶部准确率同一把尺子。

    早先分段按"一件物件一份权重"算，V2 的长条尾判没进分母，
    面图上每一段都会被压低几个百分点，还会凭空多出"这段明显跟不上"的结论。
    """

    def test_section_matches_total_accuracy(self):
        from app.core.analyze import _section_stats

        # 一个普通音符（320）+ 一个长条（头 320、尾因为晚松只到 100）
        res = run([(1000, 0, None), (2000, 0, 3000)], [(1000, 0), (2000, 0)], [(3120, 0)])
        for mode in ("v1", "v2"):
            section = _section_stats(res, 1.0, 1, mode)[0]["acc"]
            self.assertAlmostEqual(section, res.accuracy(mode), places=1, msg=mode)
        # V2 下尾判要单独算一份，两个口径本来就该不同
        self.assertNotAlmostEqual(res.accuracy("v1"), res.accuracy("v2"), places=1)

class ScoreV2SourceTest(unittest.TestCase):
    """V2 的判定必须真的来自 V2 那一遍状态机，不能拿 V1 的结果顶替。

    两套状态机不只是窗口不同：ScoreV2 还有「每帧每列预选」，同一击的归属都可能
    不一样。实测一张 ScoreV2 的图（Distant Relatives），V1 把差 150ms 的一击给了
    更早的长条，V2 按预选给了后面的单点并判 good；如果这里沿用 V1 的值，
    就会凭空报出一个漏接（2510 个音符里差 1 个，六档就少一格一致）。
    """

    def test_rice_uses_v2_judgement(self):
        bm = beatmap.parse_osu_text(
            helpers.osu_text([(1000, 0, 1600), (1200, 0, None)], od=5.0))
        frames = [(1150.0, 1), (1160.0, 0), (1300.0, 0)]
        res = match.match_replay_frames(bm, frames)
        hold, rice = res.notes
        self.assertEqual(hold.judgement_v2, "miss")
        self.assertEqual(rice.head_judgement, "good")
        self.assertEqual(rice.judgement_v2, "good")
        self.assertEqual(res.counts("v2")["good"], 1)


if __name__ == "__main__":
    unittest.main()
