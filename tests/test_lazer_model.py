"""lazer 与 stable 的判定差异：窗口、模型选择、V1 换算。

这些用例钉的是「同一份回放，两个客户端的判定不一样」这件事本身：
lazer 的窗口是 floor+0.5、PERFECT 随 OD 变；stable 的 V1 固定 16 且直接 floor。
"""

import os
import unittest

from app.core import analyze as analyze_mod
from app.core import match as match_mod
from app.core.beatmap import lazer_windows, judgement_windows
from app.core.osr import LAZER_VERSION
from tests.helpers import osu_text, osr_bytes, write


class LazerWindowTest(unittest.TestCase):
    def test_half_millisecond_offset(self):
        # lazer 把每个窗口算成 floor(值) + 0.5，stable 是直接 floor
        w = lazer_windows(7.5)
        self.assertEqual(w["great"], 41.5)
        self.assertEqual(w["ok"], 104.5)
        stable = judgement_windows(7.5, score_v2=True)
        self.assertEqual(stable["great"], 41.0)

    def test_perfect_varies_with_od(self):
        self.assertEqual(lazer_windows(0.0)["perfect"], 22.5)
        self.assertEqual(lazer_windows(5.0)["perfect"], 19.5)
        self.assertEqual(lazer_windows(10.0)["perfect"], 13.5)
        # stable 的 V1 不论 OD 都是 16
        self.assertEqual(judgement_windows(3.0)["perfect"], 16.0)
        self.assertEqual(judgement_windows(9.0)["perfect"], 16.0)


class JudgeModelTest(unittest.TestCase):
    def test_model_follows_client_version(self):
        # 判定规则由回放里的客户端版本决定，没有手动开关：两套规则混用只会算错
        self.assertEqual(analyze_mod._judge_model(_replay(LAZER_VERSION)), "lazer")
        self.assertEqual(analyze_mod._judge_model(_replay(20260924)), "stable")
        self.assertEqual(analyze_mod._judge_model(_replay(20240513)), "stable")


class LazerSourceTest(unittest.TestCase):
    """lazer 回放走事件式配对：V2 是真实判定，V1 只是换算。"""

    def _analyze(self, version):
        objects = [(1000, 0, None), (1200, 0, 1600), (1800, 1, None)]
        bm_path = write(osu_text(objects), ".osu")
        frames = [(1000, 1), (1010, 0), (1200, 1), (1600, 0), (1800, 2), (1810, 0)]
        rep = write(osr_bytes(frames, version=version), ".osr")
        return analyze_mod.analyze(rep, beatmap_path=bm_path)

    def test_lazer_replay_uses_lazer_model(self):
        data = self._analyze(LAZER_VERSION)
        self.assertEqual(data["judgeModel"], "lazer")
        self.assertEqual(data["judge"]["model"], "lazer")
        # 3 个物件、其中 1 根长条 → lazer 计 4 次判定
        self.assertEqual(sum(data["modes"]["v2"]["summary"]["counts"].values()), 4)

    def test_stable_replay_uses_stable_model(self):
        data = self._analyze(20260924)
        self.assertEqual(data["judgeModel"], "stable")
        self.assertEqual(sum(data["modes"]["v2"]["summary"]["counts"].values()), 4)


class LazerNoteLockTest(unittest.TestCase):
    """OrderedHitPolicy：note lock + Miss 窗消费。

    两个机制各自解释一类偏差，缺一个都会让逐档判定对不上回放头：
      * note lock：只要还没越过下一个音符的起点，这一击就归前一个音符（哪怕偏差一百多毫秒）；
      * Miss 窗消费：偏差超过 meh 但仍在 miss 窗内时，官方直接判 Miss 并吃掉这一击，
        不能当空敲留着，否则玩家后面按准的那一下会把它「救」成 PERFECT。
    """

    OD = 9.0  # lazer 窗口：perfect 15.5 / great 37.5 / meh 124.5 / miss 161.5

    def _counts(self, objects, frames):
        bm_path = write(osu_text(objects, od=self.OD), ".osu")
        rep = write(osr_bytes(frames, version=LAZER_VERSION), ".osr")
        data = analyze_mod.analyze(rep, beatmap_path=bm_path)
        return data["modes"]["v2"]["summary"]["counts"]

    def test_press_before_next_note_belongs_to_previous(self):
        # A=1000、B=1115；1114 按下时还没越过 B 的起点 → 这一击归 A（偏差 +114 = meh）
        counts = self._counts(
            [(1000, 0, None), (1115, 0, None)],
            [(1114, 1), (1200, 0)],
        )
        self.assertEqual(counts["meh"], 1)
        self.assertEqual(counts["miss"], 1)
        self.assertEqual(counts["perfect"], 0)

    def test_press_past_next_note_skips_to_it(self):
        # 1116 按下时已经越过 B 的起点 → A 被锁死判漏，这一击归 B（偏差 +1 = perfect）
        counts = self._counts(
            [(1000, 0, None), (1115, 0, None)],
            [(1116, 1), (1200, 0)],
        )
        self.assertEqual(counts["perfect"], 1)
        self.assertEqual(counts["miss"], 1)

    def test_too_early_press_consumes_miss_window(self):
        # 880 提前 130ms 按下：超出 meh 但仍在 miss 窗内 → 这一击直接判 Miss 并消费。
        # 1005 那一下按得很准，但物件已经判过了，不能再被救成 PERFECT。
        counts = self._counts(
            [(1010, 0, None), (1300, 0, None)],
            [(880, 1), (900, 0), (1005, 1), (1015, 0)],
        )
        self.assertEqual(counts["miss"], 2)   # 1010 被 880 判漏，1300 没人按
        self.assertEqual(counts["perfect"], 0)

    def test_press_outside_miss_window_is_ghost(self):
        # 提前 200ms 按下：连 miss 窗都过了，官方返回 false，物件留着等后面的按键
        counts = self._counts(
            [(1010, 0, None)],
            [(810, 1), (830, 0), (1005, 1), (1015, 0)],
        )
        self.assertEqual(counts["perfect"], 1)
        self.assertEqual(counts["miss"], 0)


def _replay(version):
    class _R:
        pass

    r = _R()
    r.version = version
    return r


if __name__ == "__main__":
    unittest.main()
