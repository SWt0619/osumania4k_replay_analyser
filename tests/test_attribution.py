"""失误归因：概率归一、置信度区间、耐力同类长段对照、四类互斥。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.attribution import (  # noqa: E402
    CATEGORY_LABEL,
    STAMINA_HINT,
    STAMINA_HINT_COOLDOWN_MS,
    STAMINA_RUN_BLOCKS,
    _Segment,
    _mark_stamina_hints,
    _stamina_profile,
    classify_all,
)
from app.core.beatmap import Beatmap, HitObject  # noqa: E402
from app.core.match import JudgedNote, MatchResult, match_replay  # noqa: E402
from app.core.osr import PressEvent  # noqa: E402


def _note(i, t, judgement="perfect", col=0):
    return JudgedNote(index=i, obj_index=i, column=col, note_time=t, is_hold=False,
                      end_time=None, judgement=judgement,
                      delta=None if judgement == "miss" else 0.0,
                      press_time=None if judgement == "miss" else t)


def _density_bins(rate=0.2):
    return [{"low": 0.0, "high": 20.0, "count": 100, "errors": int(100 * rate),
             "errorRate": rate}]


class StaminaRunTest(unittest.TestCase):
    """耐力：同一大类连续 6 段之后，失误明显上升才算。"""

    def _case(self, rates, category="stack", seg_notes=64, densities=None, start=0):
        """按每段失误率造音符、段、密度表。

        rates[i] 是第 i 段的失误率；音符判成 200（good）即算"有瑕疵"。
        """
        notes = []
        density_of = {}
        idx = start
        for si, rate in enumerate(rates):
            flaws = round(rate * seg_notes)
            for k in range(seg_notes):
                judgement = "good" if k < flaws else "perfect"
                notes.append(_note(idx, 1000.0 + idx * 100.0, judgement))
                density_of[idx] = densities[si] if densities else 9.0
                idx += 1
        segments = [
            _Segment(category, start + i * seg_notes, start + (i + 1) * seg_notes - 1,
                     1000.0 + (start + i * seg_notes) * 100.0,
                     1000.0 + (start + (i + 1) * seg_notes - 1) * 100.0)
            for i in range(len(rates))
        ]
        return notes, segments, density_of

    def test_rise_after_six_segments_is_reported(self):
        rates = [0.02] * STAMINA_RUN_BLOCKS + [0.30, 0.30, 0.30]
        notes, segs, dens = self._case(rates)
        out = _stamina_profile(notes, segs, dens)
        self.assertTrue(out["drop"])
        self.assertEqual(out["category"], "stack")
        self.assertEqual(out["label"], "Jack")
        self.assertIn("耐力", out["reason"])
        self.assertGreater(out["testRate"], out["baseRate"])
        self.assertGreater(out["z"], 2.0)

    def test_late_from_points_at_the_seventh_segment(self):
        rates = [0.02] * STAMINA_RUN_BLOCKS + [0.30] * 2
        notes, segs, dens = self._case(rates)
        out = _stamina_profile(notes, segs, dens)
        self.assertEqual(out["lateFrom"], segs[STAMINA_RUN_BLOCKS].start_time)

    def test_six_segments_are_not_enough(self):
        # 只有 6 段：没有"第 7 段之后"可对照
        notes, segs, dens = self._case([0.02] * STAMINA_RUN_BLOCKS)
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_short_test_window_is_ignored(self):
        # 第 7 段只有 20 个音符：两个 200 就能让比例翻倍，不可信
        notes, segs, dens = self._case([0.02] * 7, seg_notes=20)
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_flat_run_is_not_flagged(self):
        notes, segs, dens = self._case([0.06] * 10)
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_small_rise_is_not_flagged(self):
        notes, segs, dens = self._case([0.06] * 6 + [0.07] * 4)
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_alternating_categories_are_not_a_run(self):
        notes, segs, dens = self._case([0.02, 0.02, 0.30, 0.30] * 3)
        mixed = []
        for i, seg in enumerate(segs):
            mixed.append(_Segment("stack" if i % 2 == 0 else "cut",
                                  seg.start_index, seg.end_index,
                                  seg.start_time, seg.end_time))
        self.assertFalse(_stamina_profile(notes, mixed, dens)["drop"])

    def test_other_runs_are_listed(self):
        """同一张图上有两处这样掉准：主证据之外，其余长段要一并给出。

        报告只写一段会让人以为别处没问题，所以 others 要能列全（按时间排）。
        """
        a_notes, a_segs, a_dens = self._case([0.02] * STAMINA_RUN_BLOCKS + [0.30] * 3,
                                             category="stack", start=0)
        # 第二处换一个大类，否则会和前一段连成同一条长段
        b_notes, b_segs, b_dens = self._case([0.02] * STAMINA_RUN_BLOCKS + [0.35] * 3,
                                             category="cut", start=len(a_notes))
        notes, segs = a_notes + b_notes, a_segs + b_segs
        dens = {**a_dens, **b_dens}
        out = _stamina_profile(notes, segs, dens)
        self.assertTrue(out["drop"])
        self.assertEqual(len(out["others"]), 1)
        other = out["others"][0]
        self.assertNotEqual(other["fromTime"], out["fromTime"])
        self.assertEqual(other["blocks"], STAMINA_RUN_BLOCKS + 3)
        # 主证据是 z 更大的那条（第二处涨幅 35%），另列的那条在更早的位置
        self.assertGreater(out["fromTime"], other["fromTime"])

    def test_calm_run_is_ignored(self):
        notes, segs, dens = self._case([0.02] * 6 + [0.30] * 3, category="calm")
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_density_rise_vetoes_the_verdict(self):
        # 同一大类里密度从 9 涨到 12（+33%）：是这一段变难，不是没体力
        notes, segs, dens = self._case([0.02] * 6 + [0.30] * 3,
                                       densities=[9.0] * 6 + [12.0] * 3)
        self.assertFalse(_stamina_profile(notes, segs, dens)["drop"])

    def test_picks_the_strongest_run(self):
        # 前 7 段是叠（平稳），接 8 段切（第 7 段起失误飙升）：应报"切"那条
        n1, segs1, d1 = self._case([0.05] * 7, category="stack")
        n2, segs2, d2 = self._case([0.02] * 6 + [0.40] * 2, category="cut",
                                   start=len(n1))
        out = _stamina_profile(n1 + n2, segs1 + segs2, {**d1, **d2})
        self.assertTrue(out["drop"])
        self.assertEqual(out["category"], "cut")
        self.assertGreater(out["z"], 2.0)

    def test_empty_inputs(self):
        out = _stamina_profile([], [], {})
        self.assertFalse(out["drop"])
        # 没有窗口时用 None，不能是 inf（会一路进 JSON，浏览器解析不了）
        self.assertIsNone(out["lateFrom"])


class StaminaHintTest(unittest.TestCase):
    """耐力提示按冷却时间重复：15 秒内不重复，之后再来一次。"""

    @staticmethod
    def _feats(times):
        from types import SimpleNamespace
        return [SimpleNamespace(note=SimpleNamespace(note_time=t, obj_index=i))
                for i, t in enumerate(times)]

    def test_marks_first_then_respects_cooldown(self):
        # 0 / 5 / 10 / 16 / 20 / 40 秒：只有 0、16、40 三处该带提示
        profile = {"stamina": {"drop": True, "lateFrom": 0.0}}
        _mark_stamina_hints(profile, self._feats([0, 5000, 10000, 16000, 20000, 40000]))
        self.assertEqual(profile["stamina"]["hintIndexes"], [0, 3, 5])

    def test_ignores_flaws_before_window(self):
        profile = {"stamina": {"drop": True, "lateFrom": 1000.0}}
        _mark_stamina_hints(profile, self._feats([100, 200]))
        self.assertEqual(profile["stamina"]["hintIndexes"], [])

    def test_no_drop_means_no_mark(self):
        profile = {"stamina": {"drop": False, "lateFrom": 100.0}}
        _mark_stamina_hints(profile, self._feats([200]))
        self.assertNotIn("hintIndexes", profile["stamina"])

    def test_cooldown_window(self):
        self.assertEqual(STAMINA_HINT_COOLDOWN_MS, 15000.0)

    def test_hint_text_is_short_and_human(self):
        # 这句子会直接出现在失误清单的第一行，不能带参数、不能是一整段解释
        self.assertEqual(STAMINA_HINT, "此处开始疑似出现耐力不足导致的失误")


class ClassifyAllTest(unittest.TestCase):
    def _payload(self, n=260, step=110.0):
        objs = [HitObject(index=i, time=1000 + i * step, column=i % 4) for i in range(n)]
        bm = Beatmap(path="", md5="e" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        presses = []
        for i, o in enumerate(objs):
            if i % 11 == 0:
                continue
            off = [0, 3, 45, 80, 120, -60, 200, 18][i % 8]
            presses.append(PressEvent(time=o.time + off, column=o.column))
        return match_replay(bm, presses, [])

    def test_result_shape_and_mutual_exclusion(self):
        match = self._payload()
        from app.core import patterns

        contexts = patterns.build_context(match.beatmap)
        blocks = patterns.build_blocks(contexts, match.beatmap.keys,
                                       [o.is_hold for o in match.beatmap.objects])
        patterns.assign_coarse(contexts, blocks)
        atts, summary = classify_all(match, contexts)

        self.assertEqual(len(atts), sum(1 for n in match.notes if n.is_flaw))
        self.assertEqual(summary["total"], len(atts))
        self.assertEqual(sum(summary["counts"].values()), len(atts))
        for a in atts:
            self.assertIn(a.category, CATEGORY_LABEL)
            self.assertGreaterEqual(a.confidence, 0.05)
            self.assertLessEqual(a.confidence, 0.97)
            self.assertAlmostEqual(sum(a.scores.values()), 1.0, places=6)
            self.assertLessEqual(len(a.reasons), 3)
            self.assertIn("label", a.as_dict())

    def test_no_flaws_returns_empty(self):
        objs = [HitObject(index=i, time=1000 + i * 120, column=i % 4) for i in range(80)]
        bm = Beatmap(path="", md5="d" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        match = match_replay(bm, [PressEvent(time=o.time, column=o.column) for o in objs], [])
        from app.core import patterns

        contexts = patterns.build_context(match.beatmap)
        atts, summary = classify_all(match, contexts)
        self.assertEqual(atts, [])
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["share"]["ability"], 0.0)


class AttributionCriteriaRefactorTest(unittest.TestCase):
    """回归：失误归因依据重构后的核心边界约束。"""

    def test_map_break_before_dense_section_is_not_pause_distraction(self):
        from app.core import patterns
        from app.core.attribution import _distraction_signature, build_features

        # 0:01 打完一个单点，然后谱面正常休止 2 秒（Break），0:03 进入 16 NPS 密集段
        objs = [HitObject(index=0, time=1000.0, column=0)]
        for i in range(1, 25):
            objs.append(HitObject(index=i, time=3000.0 + (i - 1) * 60.0, column=i % 4))
        bm = Beatmap(path="", md5="a" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        presses = [PressEvent(time=1000.0, column=0)]
        # 休止后第一击（index=1）爆 200，其余完美
        presses.append(PressEvent(time=3085.0, column=1))
        for o in objs[2:]:
            presses.append(PressEvent(time=o.time, column=o.column))
        match = match_replay(bm, presses, [])
        contexts = patterns.build_context(bm)
        feats = build_features(match, contexts, [])
        first_flaw = [f for f in feats if f.note.obj_index == 1][0]
        paused, _broke, _easy, _jump = _distraction_signature(first_flaw)
        self.assertFalse(paused)

    def test_ln_tail_hold_duration_not_pause_and_does_not_pollute_tap_bias(self):
        from app.core import patterns
        from app.core.attribution import _distraction_signature, build_features

        objs = [
            HitObject(index=0, time=1000.0, column=0, end_time=2400.0),
            HitObject(index=1, time=2600.0, column=1),
        ]
        bm = Beatmap(path="", md5="b" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        head = JudgedNote(index=0, obj_index=0, column=0, note_time=1000.0, is_hold=True,
                          end_time=2400.0, judgement="perfect", delta=0.0, press_time=1000.0,
                          error_part="head")
        tail = JudgedNote(index=1, obj_index=0, column=0, note_time=2400.0, is_hold=True,
                          end_time=2400.0, judgement="good", delta=140.0, press_time=None,
                          error_part="tail", head_time=1000.0)
        tap = JudgedNote(index=2, obj_index=1, column=1, note_time=2600.0, is_hold=False,
                         end_time=None, judgement="good", delta=-80.0, press_time=2520.0,
                         error_part="tap")
        match = MatchResult(notes=[head, tail, tap], ghosts=[], beatmap=bm, od=8.0,
                            windows={"good": 103.0})
        contexts = patterns.build_context(bm)
        feats = build_features(match, contexts, [])
        tail_f = [f for f in feats if f.is_tail][0]
        tap_f = [f for f in feats if not f.is_tail][0]
        paused, _b, _e, _j = _distraction_signature(tail_f)
        self.assertFalse(paused)
        # 尾判的 +140ms 不应污染后续单点的 recent_mean（前面只有 head 的 0ms）
        self.assertAlmostEqual(tap_f.recent_mean, 0.0, places=5)

    def test_jack_collapse_covers_100_and_50_and_consecutive_failures(self):
        from app.core import patterns
        from app.core.attribution import build_features

        # 同一列 6 连纵连（每 100ms 一击）：前 2 击完美，第 3/4/5/6 击分别爆 200/100/50/miss
        objs = [HitObject(index=i, time=1000.0 + i * 100.0, column=0) for i in range(6)]
        bm = Beatmap(path="", md5="c" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        judges = ["perfect", "perfect", "good", "ok", "meh", "miss"]
        deltas = [0.0, 2.0, 85.0, 110.0, 130.0, None]
        notes = [
            JudgedNote(index=i, obj_index=i, column=0, note_time=o.time, is_hold=False,
                       end_time=None, judgement=judges[i], delta=deltas[i],
                       press_time=None if deltas[i] is None else o.time + deltas[i])
            for i, o in enumerate(objs)
        ]
        match = MatchResult(notes=notes, ghosts=[], beatmap=bm, od=8.0, windows={"good": 103.0})
        contexts = patterns.build_context(bm)
        feats = build_features(match, contexts, [])
        self.assertEqual(len(feats), 4)
        for f in feats:
            self.assertTrue(f.jack_collapse, f.note.judgement)

    def test_stamina_window_respects_to_time_and_category(self):
        from app.core.attribution import _in_stamina_window

        st = {
            "drop": True,
            "lateFrom": 30000.0,
            "toTime": 60000.0,
            "category": "stack",
            "windows": [{"lateFrom": 30000.0, "toTime": 60000.0, "category": "stack"}],
        }
        self.assertTrue(_in_stamina_window(st, 45000.0, "stack"))
        # 超出结束时间或切换为其他键型后不再误挂耐力不足
        self.assertFalse(_in_stamina_window(st, 90000.0, "stack"))
        self.assertFalse(_in_stamina_window(st, 45000.0, "cut"))

    def test_rhythm_ratio_does_not_reward_alternating_jitter(self):
        from app.core.attribution import ErrorFeature, _score_rhythm

        note = _note(0, 1000.0, "good")
        jitter = ErrorFeature(note=note, ctx=None, recent_mean=0.0, recent_abs_median=20.0,
                              recent_stdev=20.0, recent_sign_consistency=0.5)
        shifted = ErrorFeature(note=note, ctx=None, recent_mean=20.0, recent_abs_median=20.0,
                               recent_stdev=5.0, recent_sign_consistency=1.0)
        s_jitter, _ = _score_rhythm(jitter, {"flaw_rate": 0.05})
        s_shifted, _ = _score_rhythm(shifted, {"flaw_rate": 0.05})
        self.assertAlmostEqual(s_jitter, 0.0, places=5)
        self.assertGreater(s_shifted, 0.4)

    def test_isolated_easy_miss_triggers_distraction_signature(self):
        from app.core.attribution import ErrorFeature, _distraction_signature

        miss = _note(0, 5000.0, "miss")
        f = ErrorFeature(note=miss, ctx=None, density_pct=0.2, difficulty_pct=0.2,
                         errors_near_1_5s=0, recovery=1.0)
        _p, _b, easy_miss, _j = _distraction_signature(f)
        self.assertTrue(easy_miss)

    def test_clean_run_ceiling_is_zero(self):
        from app.core import patterns
        from app.core.attribution import build_profile

        objs = []
        t = 1000.0
        for i in range(140):
            objs.append(HitObject(index=i, time=t, column=i % 4))
            t += 120.0 if i < 60 else 60.0
        bm = Beatmap(path="", md5="f" * 32, keys=4, od=8, hp=8, ar=5, objects=objs)
        match = match_replay(bm, [PressEvent(time=o.time, column=o.column) for o in objs], [])
        prof = build_profile(match, patterns.build_context(bm))
        self.assertEqual(prof["ceiling"], 0.0)


if __name__ == "__main__":
    unittest.main()
