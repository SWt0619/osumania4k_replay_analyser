"""配对与判定：命中窗口、不消耗规则、长按合并口径、两套计分。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.beatmap import HitObject, judgement_windows  # noqa: E402
from app.core.match import (  # noqa: E402
    _hold_judgement,
    _scaled_windows,
    compare_with_header,
    match_replay,
    v1_weight,
)
from app.core.osr import PressEvent, ReleaseEvent  # noqa: E402
from app.core.beatmap import Beatmap  # noqa: E402


def _beatmap(objects, keys=4, od=8.0):
    objs = []
    for i, (t, col, end) in enumerate(sorted(objects)):
        objs.append(HitObject(index=i, time=t, column=col, end_time=end))
    return Beatmap(path="", md5="f" * 32, keys=keys, od=od, hp=8, ar=5, objects=objs,
                   timing_points=[], meta={}, general={}, events=[])


def _press(t, col):
    return PressEvent(time=t, column=col)


class PairingTest(unittest.TestCase):
    def test_early_press_becomes_ghost(self):
        bm = _beatmap([(1000, 0, None)])
        res = match_replay(bm, [_press(700, 0)], [])
        self.assertEqual(res.notes[0].judgement, "miss")
        self.assertEqual(len(res.ghosts), 1)

    def test_late_press_does_not_consume_next_note(self):
        # 第一颗漏了，那一下按键应该留给第二颗（偏早），不能连锁判成两个漏
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1180, 0)], [])
        self.assertEqual([n.judgement for n in res.notes], ["miss", "great"])

    def test_hit_within_window(self):
        bm = _beatmap([(1000, 0, None)])
        res = match_replay(bm, [_press(1060, 0)], [])
        self.assertEqual(res.notes[0].judgement, "good")
        self.assertEqual(res.notes[0].delta, 60.0)

    def test_press_on_other_column_is_ghost(self):
        bm = _beatmap([(1000, 0, None)])
        res = match_replay(bm, [_press(1000, 1)], [])
        self.assertEqual(res.notes[0].judgement, "miss")
        self.assertEqual(len(res.ghosts), 1)

    def test_empty_replay_marks_everything_miss(self):
        bm = _beatmap([(1000, 0, None), (1200, 1, None)])
        res = match_replay(bm, [], [])
        self.assertEqual([n.judgement for n in res.notes], ["miss", "miss"])
        self.assertEqual(res.accuracy(), 0.0)

    def test_notes_are_sorted_and_indexed(self):
        bm = _beatmap([(1200, 1, None), (1000, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1200, 1)], [])
        self.assertEqual([n.index for n in res.notes], [0, 1])
        self.assertEqual([n.note_time for n in res.notes], [1000.0, 1200.0])

    def test_out_of_range_column_press_is_ghost(self):
        bm = _beatmap([(1000, 0, None)], keys=4)
        res = match_replay(bm, [_press(1000, 7)], [])
        self.assertEqual(len(res.ghosts), 1)


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.w = judgement_windows(8.0)

    def test_hold_head_and_tail_combined(self):
        self.assertEqual(_hold_judgement(0, 0, self.w), "perfect")
        self.assertEqual(_hold_judgement(10, 5, self.w), "perfect")

    def test_hold_miss_when_released_far_early(self):
        self.assertEqual(_hold_judgement(0, -140, self.w), "miss")

    def test_hold_miss_when_released_far_late(self):
        # stable 把晚松镜像回 end - (release - end)，所以晚松和早松一样以 W50（OD8 = 127ms）为界：
        # 120ms 还在窗口内（合并误差 → 200），128ms 才是 MISS
        self.assertEqual(_hold_judgement(0, 120, self.w), "good")
        self.assertEqual(_hold_judgement(0, 127, self.w), "good")
        self.assertEqual(_hold_judgement(0, 128, self.w), "miss")
        self.assertEqual(_hold_judgement(0, -128, self.w), "miss")

    def test_hold_degraded_by_combined_error(self):
        # 头尾都在 200 窗口内，但合并误差超过 GREAT 的两倍 → 掉到 200
        self.assertEqual(_hold_judgement(60, 60, self.w), "good")

    def test_hold_without_release_is_miss(self):
        self.assertEqual(_hold_judgement(0, None, self.w), "miss")

    def test_hold_release_sets_delta_and_dropped(self):
        bm = _beatmap([(1000, 0, 2000)])
        res = match_replay(bm, [_press(1000, 0)], [ReleaseEvent(time=1800, column=0)])
        n = res.notes[0]
        self.assertEqual(n.release_delta, -200.0)
        self.assertEqual(n.judgement, "miss")
        self.assertTrue(n.dropped)


class HoldLateReleaseTest(unittest.TestCase):
    """晚松的容差：以前只到 OK 窗（103ms），stable 给到 W50（127ms）。"""

    def test_matches_stable_window(self):
        w = judgement_windows(8.0)
        self.assertEqual(w["ok"], 103.0)
        self.assertEqual(w["meh"], 127.0)
        self.assertEqual(_hold_judgement(0, 110, w), "good")
        self.assertEqual(_hold_judgement(0, 126, w), "good")
        self.assertEqual(_hold_judgement(0, 129, w), "miss")


class ScaledWindowsTest(unittest.TestCase):
    """判定窗按 mod 缩放：HR ÷1.4、EZ ×1.4、DT ×1.5、HT ×0.75，最后向零截断。"""

    def test_dt_widens(self):
        base = judgement_windows(8.0)
        dt = _scaled_windows(base, ["DT"])
        self.assertEqual(dt["perfect"], 24.0)      # 16 × 1.5
        self.assertEqual(dt["great"], 60.0)        # 40 × 1.5
        self.assertGreater(dt["meh"], base["meh"])

    def test_ht_narrows(self):
        base = judgement_windows(8.0)
        ht = _scaled_windows(base, ["HT"])
        self.assertEqual(ht["perfect"], 12.0)      # 16 × 0.75

    def test_hr_and_ez(self):
        base = judgement_windows(8.0)
        self.assertEqual(_scaled_windows(base, ["HR"])["great"], 28.0)   # 40 / 1.4 = 28.57 → 28
        self.assertEqual(_scaled_windows(base, ["EZ"])["great"], 56.0)   # 40 × 1.4

    def test_no_mod_is_identity(self):
        base = judgement_windows(8.0)
        self.assertIs(_scaled_windows(base, None), base)
        self.assertIs(_scaled_windows(base, ["HD"]), base)


class HoldTailPolicyTest(unittest.TestCase):
    """尾判时序：官方第一次松手就定判，旧实现取最后一次。"""

    def _tail(self, policy, releases):
        import app.core.match as match_mod

        old = match_mod.HOLD_TAIL_POLICY
        match_mod.HOLD_TAIL_POLICY = policy
        try:
            bm = _beatmap([(1000, 0, 2000)])
            res = match_replay(
                bm,
                [_press(1000, 0)],
                [ReleaseEvent(time=t, column=0) for t in releases],
            )
            return res.notes[0]
        finally:
            match_mod.HOLD_TAIL_POLICY = old

    def test_first_release_decides_tail(self):
        # 体中 1900 松手（-100ms），按回后 2000 再松；官方按第一次算，落在 200
        n = self._tail("first", [1900, 2000])
        self.assertEqual(n.tail_judgement, "good")
        self.assertFalse(n.body_break)

    def test_last_release_is_old_behavior(self):
        # 旧实现取最后一次 2000，尾判完美；这就是面条图上偏高的来源
        n = self._tail("last", [1900, 2000])
        self.assertEqual(n.tail_judgement, "perfect")

    def test_early_break_still_marks_miss(self):
        # 1800 松手（-200ms）已经超出 1.5 倍 MEH 窗口，尾判 MISS 且 body_break
        n = self._tail("first", [1800, 2000])
        self.assertEqual(n.tail_judgement, "miss")
        self.assertTrue(n.body_break)


class ScoringTest(unittest.TestCase):
    def test_v1_accuracy_weights(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1000, 0)], [])
        self.assertEqual(res.accuracy(), 50.0)
        self.assertEqual(v1_weight(res.notes[0]), 1.0)
        self.assertEqual(v1_weight(res.notes[1]), 0.0)

    def test_max_and_300_share_weight(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1230, 0)], [])
        self.assertEqual([n.judgement for n in res.notes], ["perfect", "great"])
        self.assertEqual(res.accuracy(), 100.0)

    def test_full_perfect_scores_one_million(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1200, 0)], [])
        self.assertEqual(res.score_v2()[0], 1000000)
        self.assertEqual(res.score_v2()[1], "SS")

    def test_score_v2_drops_with_miss(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1000, 0)], [])
        score, grade = res.score_v2()
        self.assertLess(score, 1000000)
        self.assertIn(grade, ("C", "D"))

    def test_score_v2_lazer_matches_stable_on_full_perfect(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1200, 0)], [])
        self.assertEqual(res.score_v2()[0], res.score_v2(lazer=True)[0])

    def test_max_combo_resets_on_miss(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None), (1400, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1400, 0)], [])
        self.assertEqual(res.max_combo(), 1)

    def test_empty_match(self):
        bm = _beatmap([])
        res = match_replay(bm, [], [])
        self.assertEqual(res.accuracy(), 0.0)
        self.assertEqual(res.counts()["miss"], 0)
        self.assertEqual(res.score_v2()[0], 0)


class HeaderCompareTest(unittest.TestCase):
    def test_header_mapping(self):
        bm = _beatmap([(1000, 0, None), (1200, 0, None), (1400, 0, None)])
        res = match_replay(bm, [_press(1000, 0), _press(1200, 0)], [])
        cmp = compare_with_header(res, {"perfect": 0, "great": 2, "good": 0, "ok": 0,
                                        "meh": 0, "miss": 1})
        self.assertTrue(cmp["match_300"])
        self.assertTrue(cmp["match_miss"])
        self.assertEqual(cmp["total_header"], 3)


class ScaledWindowsTest(unittest.TestCase):
    """判定窗按真实倍速缩放；lazer 的「区间 + 0.5」不能被缩放吃掉。

    1.35× 的 DT 回放曾经被当成 1.5×，窗口宽了 11%，边界上的音全判成一档更高
    （实测多 99 个 PERFECT）。而 lazer 的表是 floor(区间)+0.5，直接乘会连那半毫秒
    一起放大 —— 要先把 0.5 减掉、缩放、再取整补回来。
    """

    STABLE = {"perfect": 16.0, "great": 40.0, "good": 73.0, "ok": 103.0, "meh": 127.0, "miss": 164.0}
    LAZER = {"perfect": 16.5, "great": 40.5, "good": 73.5, "ok": 103.5, "meh": 127.5, "miss": 164.5}

    def test_rate_is_used_for_dt(self):
        out = _scaled_windows(self.STABLE, ["DT"], rate=1.35)
        self.assertEqual(out["great"], 54.0)      # int(40 * 1.35)
        self.assertEqual(out["perfect"], 21.0)

    def test_rate_is_used_for_ht(self):
        out = _scaled_windows(self.STABLE, ["HT"], rate=0.8)
        self.assertEqual(out["great"], 32.0)

    def test_missing_rate_falls_back_to_legacy(self):
        self.assertEqual(_scaled_windows(self.STABLE, ["DT"], rate=1.0)["great"], 60.0)
        self.assertEqual(_scaled_windows(self.STABLE, ["HT"], rate=None)["great"], 30.0)

    def test_lazer_half_window_stays_half(self):
        out = _scaled_windows(self.LAZER, ["DT"], rate=1.35, half=True)
        # floor(16 × 1.35) + 0.5 = 21.5，而不是 16.5 × 1.35 = 22.275
        self.assertEqual(out["perfect"], 21.5)
        self.assertEqual(out["great"], 54.5)

    def test_no_rate_mods_untouched(self):
        self.assertIs(_scaled_windows(self.LAZER, ["HD"], rate=1.35, half=True), self.LAZER)


if __name__ == "__main__":
    unittest.main()
