"""lazer 判定状态机的行为用例。

钉的是「什么时候判、判成什么」：长条中途松手能按回来、尾判在最后一次松手时结算、
头没打中才封顶 Meh、note lock 把越过的物件锁死。每一条都对应事件式配对做错的地方。
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import beatmap, lazer_engine  # noqa: E402
from tests import helpers  # noqa: E402

# OD 5：19.5 / 49.5 / 82.5 / 112.5 / 136.5，miss 173.5
OD = 5.0


def run(objects, frames, od=OD):
    bm = beatmap.parse_osu_text(helpers.osu_text(objects, od=od))
    return lazer_engine.match_lazer(bm, frames, beatmap.lazer_windows(od))


class HoldResumeTest(unittest.TestCase):
    """长条本体中松手只是断连，按回来继续按完——尾判用最后一次松手。"""

    def test_release_then_press_again_is_meh_not_miss(self):
        """本体中松手（尾判还没产生）会记 body break，但按回来后尾巴仍能结算。

        以前事件式配对在第一次松手就当场结算，1200 松手 = 提前 800ms ⇒ 直接判漏；
        lazer 里这一下只是断连，尾巴按最后一次松手算、封顶 Meh。
        """
        sim = run([(1000, 0, 2000)],
                  [(1000, 1), (1200, 0), (1300, 1), (2000, 0), (2010, 0)])
        n = sim.notes[0]
        self.assertEqual(n.head_judgement, "perfect")
        self.assertEqual(n.tail_judgement, "meh")
        self.assertTrue(n.body_break)

    def test_single_release_inside_window_keeps_grade(self):
        # 只松一次手、且在尾判窗口内：body 跟着尾判走，不封顶
        sim = run([(1000, 0, 2000)], [(1000, 1), (1990, 0), (2000, 0)])
        self.assertEqual(sim.notes[0].tail_judgement, "perfect")
        self.assertFalse(sim.notes[0].body_break)

    def test_early_release_beyond_window_is_miss(self):
        # 松手 1700：-300/1.5 = -200 超出 meh(136.5)，这一下不判；到期时补 Miss
        sim = run([(1000, 0, 2000)], [(1000, 1), (1700, 0), (2400, 0)])
        self.assertEqual(sim.notes[0].tail_judgement, "miss")


class TailCapTest(unittest.TestCase):
    def test_early_release_does_not_cap(self):
        """松手时 body 还没判，所以「提前松」不触发封顶（只有级联打断才封）。"""
        # 1960 松手：-40/1.5 = -26.7 → great
        sim = run([(1000, 0, 2000)], [(1000, 1), (1960, 0), (1970, 0)])
        self.assertEqual(sim.notes[0].tail_judgement, "great")

    def test_head_miss_caps_tail_to_meh(self):
        # 1160 按下：头偏 160 在 meh(136.5)~miss(173.5) 之间 → 头 Miss
        # 2000 松手：尾偏 0 → 本该 perfect，但头没中 ⇒ 压到 meh
        sim = run([(1000, 0, 2000)], [(1160, 1), (2000, 0), (2010, 0)])
        n = sim.notes[0]
        self.assertEqual(n.head_judgement, "miss")
        self.assertEqual(n.tail_judgement, "meh")


class NoteLockTest(unittest.TestCase):
    """下一件物件的 StartTime 一到，前一件就锁死（OrderedHitPolicy）。"""

    def test_press_after_next_start_skips_locked_note(self):
        # 1105 按下：1000 的 next 是 1100，t >= 1100 ⇒ 1000 不可打
        sim = run([(1000, 0, None), (1100, 0, None)],
                  [(1105, 1), (1110, 0), (1300, 0)])
        self.assertEqual(sim.notes[0].head_judgement, "miss")
        self.assertEqual(sim.notes[1].head_judgement, "perfect")

    def test_press_before_next_start_hits_earlier_note(self):
        # 1095 按下：还没到 1100，这一击归 1000（偏 95 → ok）
        sim = run([(1000, 0, None), (1100, 0, None)],
                  [(1095, 1), (1100, 0), (1300, 0)])
        self.assertEqual(sim.notes[0].head_judgement, "ok")
        self.assertEqual(sim.notes[1].head_judgement, "miss")


class ExpireTest(unittest.TestCase):
    def test_unpressed_note_expires_to_miss(self):
        sim = run([(1000, 0, None)], [(1500, 0)])
        self.assertEqual(sim.notes[0].head_judgement, "miss")

    def test_head_expiry_uses_meh_window(self):
        # 1200 按下（偏 200 超 miss 窗）→ 不受理；1000 早该在 start+136.5 判漏
        sim = run([(1000, 0, None)], [(1200, 1), (1210, 0)])
        self.assertEqual(sim.notes[0].head_judgement, "miss")

    def test_unit_count_is_head_plus_tail(self):
        sim = run([(1000, 0, 2000), (1500, 1, None)],
                  [(1000, 1), (1500, 2), (2000, 2), (2010, 0)])
        counts = {g: 0 for g in ("perfect", "great", "good", "ok", "meh", "miss")}
        for n in sim.notes:
            counts[n.head_judgement] += 1
            if n.is_hold:
                counts[n.tail_judgement] += 1
        self.assertEqual(sum(counts.values()), 3)   # 一个长条的 头+尾，一个单点


class DisplayPositionTest(unittest.TestCase):
    """回放页那根「实际击打 / 实际松手」的位置线只认真实输入。

    判定换到状态机之后，漏接是「到期补判」出来的，没有一个按下的瞬间。之前把头判
    时刻直接写进 press_time，漏接音符在画面上会凭空多出一根 +130ms 的按键线，
    还会被算进整局偏移、UR 和松手偏差统计。
    """

    def test_missed_note_has_no_press_position(self):
        # 1000 的音符一直没按：到期判漏，不能记成「按在 136.5 那一帧」
        sim = run([(1000, 0, None)], [(0, 0), (1200, 0)])
        n = sim.notes[0]
        self.assertEqual(n.head_judgement, "miss")
        self.assertIsNone(n.delta)
        self.assertIsNone(n.press_time)

    def test_press_inside_miss_window_keeps_real_position(self):
        # 1140 按下：超出 meh(136.5)、还在 miss(173.5) 内 ⇒ 判漏，但这一下真的按了
        sim = run([(1000, 0, None)], [(1140, 1), (1150, 0)])
        n = sim.notes[0]
        self.assertEqual(n.head_judgement, "miss")
        self.assertEqual(n.delta, 140)
        self.assertEqual(n.press_time, 1140)

    def test_hold_tail_miss_without_release_has_no_release_position(self):
        # 只按了头、之后一直按着没松：尾判到期补 Miss，不能记「松手在 2204」
        sim = run([(1000, 0, 2000)], [(1000, 1)])
        n = sim.notes[0]
        self.assertEqual(n.tail_judgement, "miss")
        self.assertIsNone(n.release_delta)

    def test_hold_early_release_keeps_real_release_position(self):
        # 1700 松手，尾偏 -300 判漏，但那一下是真松手，位置要留
        sim = run([(1000, 0, 2000)], [(1000, 1), (1700, 0), (2400, 0)])
        n = sim.notes[0]
        self.assertEqual(n.tail_judgement, "miss")
        self.assertEqual(n.release_delta, -300)


if __name__ == "__main__":
    unittest.main()
