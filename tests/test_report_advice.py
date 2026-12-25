"""报告里的「具体建议」：密度分界与段落、建议的合并/排序/截断。

这些逻辑直接决定用户看到的建议有没有信息量，所以单独锁住：
分界必须带「本图内」、段落要能被定位、同类建议不能重复占位。
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import report  # noqa: E402


def _payload(profile=None, timeline=None, msd=0.0):
    return {
        "categories": {"profile": {"density_profile": profile or []}},
        "densityTimeline": timeline or [],
        "msd": {"overall": msd},
    }


# 真实一局的分档（2~18 NPS 2.5%，23~25 升到 7.1%）
PROFILE = [
    {"low": 2, "high": 18, "count": 852, "errors": 21, "errorRate": 0.025},
    {"low": 18, "high": 21, "count": 1029, "errors": 37, "errorRate": 0.036},
    {"low": 21, "high": 22, "count": 530, "errors": 19, "errorRate": 0.036},
    {"low": 22, "high": 23, "count": 685, "errors": 45, "errorRate": 0.066},
    {"low": 23, "high": 25, "count": 1743, "errors": 124, "errorRate": 0.071},
]


def _timeline(dense_windows, windows=30, window_ms=4000):
    out = []
    for i in range(windows):
        dense = i in dense_windows
        out.append({
            "t0": i * window_ms,
            "t1": (i + 1) * window_ms,
            "density": 24.0 if dense else 15.0,
            "notes": 40,
            "errors": 2 if dense else 0,
        })
    return out


class DensitySplitTest(unittest.TestCase):
    def test_threshold_is_first_bin_that_jumps(self):
        split = report._density_split(_payload(PROFILE, _timeline({5, 6})))
        self.assertIsNotNone(split)
        # 22~23 这一档是第一处明显上升（6.6% 对 2.5%）
        self.assertEqual(split["threshold"], 22.0)
        self.assertAlmostEqual(split["lowRate"], 0.025, places=3)

    def test_flat_profile_gives_nothing(self):
        flat = [
            {"low": 2, "high": 18, "count": 800, "errors": 20, "errorRate": 0.025},
            {"low": 18, "high": 25, "count": 900, "errors": 23, "errorRate": 0.026},
        ]
        self.assertIsNone(report._density_split(_payload(flat, _timeline(set()))))

    def test_small_bins_are_ignored(self):
        tiny = [
            {"low": 2, "high": 18, "count": 20, "errors": 5, "errorRate": 0.25},
            {"low": 18, "high": 25, "count": 900, "errors": 30, "errorRate": 0.033},
        ]
        self.assertIsNone(report._density_split(_payload(tiny, _timeline(set()))))

    def test_segments_merge_adjacent_and_split_on_gap(self):
        # 5-7 连成一段，12-13 另一段，中间隔了 4 个窗口必须断开
        segs = report._dense_segments(_timeline({5, 6, 7, 12, 13, 20}), 20.0)
        self.assertEqual(len(segs), 3)
        # 最长的一段排在最前（5~7 共 3 个窗口 = 12000ms）
        self.assertEqual(segs[0], (20000, 32000))
        self.assertEqual(sorted(segs), [(20000, 32000), (48000, 56000), (80000, 84000)])

    def test_text_says_within_this_map(self):
        text = report._density_ceiling(_payload(PROFILE, _timeline({5, 6, 7})))
        # 限定语不能丢：这是「本图内」的分界，不是玩家的能力上限
        self.assertIn("本图内", text)
        self.assertIn("22 NPS", text)
        self.assertIn("0:20–0:32", text)

    def test_advice_carries_range_and_rate(self):
        adv = report._density_advice(_payload(PROFILE, _timeline({5, 6, 7})))
        self.assertIsNotNone(adv)
        self.assertEqual(adv["rates"], [0.9])
        self.assertEqual(adv["timeRange"], [20000, 32000])
        self.assertIn("本图内", adv["body"])
        self.assertEqual(adv["weight"], 2)

    def test_no_segments_still_advises_without_range(self):
        # 分档有明显上升、但时间线里没有超过阈值的窗口：给通用建议，别编时间段
        adv = report._density_advice(_payload(PROFILE, _timeline(set())))
        self.assertIsNone(adv)


class FinalizeAdviceTest(unittest.TestCase):
    def test_same_tag_is_merged(self):
        items = [
            {"tag": "ability", "title": "降速练", "rate": 0.9},
            {"tag": "ability", "title": "先单独练 1:00–1:20", "timeRange": [60000, 80000], "rate": 0.9, "weight": 2},
            {"tag": "ability", "title": "专项练 Jumpstream"},
        ]
        out = report._finalize_advice(items, {"ability": 0.7})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["title"], "先单独练 1:00–1:20")
        self.assertEqual(out[0]["subs"], ["降速练", "专项练 Jumpstream"])

    def test_overlapping_sub_item_is_dropped(self):
        items = [
            {"tag": "ability", "title": "主段", "timeRange": [32000, 48000], "weight": 2},
            {"tag": "ability", "title": "重叠段", "timeRange": [40000, 80000]},
            {"tag": "ability", "title": "另一段", "timeRange": [90000, 100000]},
        ]
        out = report._finalize_advice(items, {"ability": 0.5})
        self.assertEqual(out[0]["subs"], ["另一段"])

    def test_at_most_three_and_sorted_by_priority(self):
        items = [
            {"tag": "slip", "title": "热身"},
            {"tag": "distraction", "title": "缩短单次练习"},
            {"tag": "ability", "title": "先单独练 0:10–0:20", "timeRange": [10000, 20000]},
            {"tag": "rhythm", "title": "先校一遍偏移", "body": "universal offset"},
        ]
        out = report._finalize_advice(items, {"ability": 0.5, "rhythm": 0.2,
                                              "distraction": 0.1, "slip": 0.2})
        self.assertEqual(len(out), 3)
        # offset 最省时间，永远排第一
        self.assertEqual(out[0]["tag"], "rhythm")
        # 每个类别只留一条主建议，不会出现同类并列
        tags = [a["tag"] for a in out]
        self.assertEqual(len(tags), len(set(tags)))

    def test_empty_input(self):
        self.assertEqual(report._finalize_advice([], {}), [])

    def test_priority_prefers_specific_times(self):
        a = {"tag": "ability", "title": "x", "timeRange": [0, 1000]}
        b = {"tag": "ability", "title": "y"}
        share = {"ability": 0.5}
        self.assertGreater(report._advice_priority(a, share),
                           report._advice_priority(b, share))


class PracticeRateTest(unittest.TestCase):
    """段位 → 练习倍率：Reform 10 及以下 0.9；Alpha~Gamma 两档；Delta 及以上抬一档。"""

    def test_low_dan_single_rate(self):
        self.assertEqual(report._practice_rates(_payload(msd=25.0)), [0.9])

    def test_alpha_two_rates(self):
        # Alpha 11 段 ≈ MSD 27.21
        self.assertEqual(report._practice_rates(_payload(msd=28.0)), [0.95, 0.9])

    def test_gamma_still_two_rates(self):
        # Gamma 13 段 ≈ 30.35，仍属 alpha-delta 那一档
        self.assertEqual(report._practice_rates(_payload(msd=31.0)), [0.95, 0.9])

    def test_delta_uses_fast_pair(self):
        # Delta 14 段 ≈ 32.29
        self.assertEqual(report._practice_rates(_payload(msd=33.0)), [0.96, 0.92])

    def test_dan_value_overrides_msd(self):
        # 前端传回来的混合链段位优先，别用 MSD 顶替
        self.assertEqual(report._practice_rates(_payload(msd=25.0), 12.0), [0.95, 0.9])
        self.assertEqual(report._practice_rates(_payload(msd=33.0), 9.0), [0.9])

    def test_missing_msd_falls_back(self):
        self.assertEqual(report._practice_rates(_payload()), [0.9])
        self.assertEqual(report._practice_rates({}), [0.9])

    def test_density_advice_body_lists_rates(self):
        adv = report._density_advice(_payload(PROFILE, _timeline({5, 6}), msd=28.0), [0.95, 0.9])
        self.assertEqual(adv["rates"], [0.95, 0.9])
        self.assertIn("按 0.9 / 0.95×", adv["body"])

    def test_ability_advice_body_lists_rates(self):
        high = report._advice_ability(0.5, [0.96, 0.92])
        self.assertEqual(high["rates"], [0.96, 0.92])
        self.assertIn("用 0.92 / 0.96 倍速", high["body"])
        low = report._advice_ability(0.5, [0.9])
        self.assertIn("用 0.9 倍速", low["body"])


class FastModeTest(unittest.TestCase):
    """v1 98.5% 以上改成提速练：Reform 10 及以下 1.1，Alpha~Gamma 1.05+1.1，Delta 以上只给 1.05。"""

    def test_low_dan_single_fast_rate(self):
        self.assertEqual(report._practice_rates({}, 9.0, 99.1), [1.1])

    def test_alpha_two_fast_rates(self):
        self.assertEqual(report._practice_rates({}, 12.0, 98.6), [1.05, 1.1])

    def test_delta_single_fast_rate(self):
        self.assertEqual(report._practice_rates({}, 14.5, 99.9), [1.05])

    def test_below_threshold_keeps_slow(self):
        self.assertEqual(report._practice_rates({}, 9.0, 98.49), [0.9])

    def test_advice_marks_full_map(self):
        adv = report._advice_faster([1.1], 99.2)
        self.assertTrue(adv["fullMap"])
        self.assertEqual(adv["rates"], [1.1])
        self.assertIn("全曲", adv["body"])

    def test_evaluation_switches_to_faster(self):
        payload = _payload(PROFILE, _timeline({5, 6}), msd=25.0)
        payload.update({
            "accuracyV1": 99.1,
            "summary": {"accuracy": 99.1, "ur": 60, "medianDelta": 0.5, "errorRate": 1.0},
            "categories": {"total": 5,
                           "counts": {"ability": 3, "rhythm": 1, "distraction": 1, "slip": 0},
                           "share": {"ability": 0.6},
                           "profile": {"density_profile": PROFILE}},
        })
        ev = report.build_evaluation(payload)
        fast = [a for a in ev["advice"] if a.get("fullMap")]
        self.assertTrue(fast)
        self.assertEqual(fast[0]["rates"], [1.1])
        # 降速 / 分段那两类建议不该再出现
        self.assertFalse([a for a in ev["advice"] if a.get("timeRange")])


class StaminaParagraphTest(unittest.TestCase):
    """耐力那一段要把「其他类似的地方」也列全。

    只写一处会让人以为别处没问题，实际上一张长图上常有几段是同样的写法。
    """

    def _run(self, others):
        stamina = {
            "drop": True, "label": "Tech", "blocks": 13,
            "fromTime": 12000, "toTime": 52000,
            "baseRate": 0.08, "testRate": 0.20,
            "lateFrom": 30000, "others": others,
        }
        payload = _payload()
        payload["categories"] = {"profile": {"density_profile": [],
                                             "stamina": stamina}}
        payload["summary"] = {"accuracy": 95.0, "ur": 200, "medianDelta": 1.0,
                              "absMedian": 9.0, "errorRate": 6.0, "maxCombo": 900}
        payload["judgeMode"] = "v1"
        payload["accuracyV1"] = 95.0
        ev = report.build_evaluation(payload, 9.0)
        return [p for p in ev["paragraphs"] if "耐力" in p]

    def test_other_spots_are_appended(self):
        others = [{"fromTime": 65000, "blocks": 9, "label": "Tech"},
                  {"fromTime": 132000, "blocks": 8, "label": "Tech"}]
        paras = self._run(others)
        self.assertTrue(paras)
        self.assertIn("其他类似的地方还有", paras[0])
        self.assertIn("1:05", paras[0])
        self.assertIn("2:12", paras[0])

    def test_no_others_keeps_sentence_clean(self):
        paras = self._run([])
        self.assertTrue(paras)
        self.assertNotIn("其他类似的地方", paras[0])

    def test_others_use_run_start_not_drop_point(self):
        # 列的是「这段从哪儿开始」，和主证据的 0:12 同一个口径
        paras = self._run([{"fromTime": 65000, "blocks": 9, "label": "Tech"}])
        self.assertIn("1:05", paras[0])


class SimpleModeTest(unittest.TestCase):
    """Intro 1 ~ Reform 3 走简易版：只给数据、推荐曲目和几条能马上照做的建议。"""

    def _run(self, dan, acc=88.4, ur=220, median=-15, msd=0.0, **extra):
        payload = _payload(msd=msd)
        payload["summary"] = {
            "accuracy": acc, "ur": ur, "medianDelta": median,
            "absMedian": abs(median), "errorRate": 8.0, "maxCombo": 120,
        }
        payload["judgeMode"] = "v1"
        payload.update(extra)
        return report.build_evaluation(payload, dan)

    def test_low_dan_uses_simple(self):
        # Reform 3 high 是 3.4，也要算在入门线内
        for dan in (-2.0, 1.0, 3.0, 3.4):
            with self.subTest(dan=dan):
                ev = self._run(dan)
                self.assertTrue(ev["simple"])
                # 简易版也要有亮点和短板，不能只剩一张空表
                self.assertTrue(ev["strengths"])
                self.assertTrue(ev["weaknesses"])

    def test_simple_notes_avoid_advanced_terms(self):
        # 入门档只讲准确率、误差、连击、偏移，键型/锚度这些留到完整报告
        ev = self._run(2.0, acc=88.0, ur=210, median=-14)
        joined = " ".join(ev["strengths"] + ev["weaknesses"])
        for word in ("键型", "锚", "密度", "耐力", "分段", "pattern", "Jack", "Tech"):
            self.assertNotIn(word, joined)
        self.assertLessEqual(len(ev["strengths"]), 3)
        self.assertLessEqual(len(ev["weaknesses"]), 3)

    def test_simple_notes_quote_this_run(self):
        ev = self._run(2.0, acc=96.0, ur=120, median=2)
        joined = " ".join(ev["strengths"] + ev["weaknesses"])
        self.assertIn("96.00%", joined)
        self.assertIn("UR 120", joined)

    def test_perfect_simple_run_has_both_columns(self):
        # 挑不出短板时也要给一句解释，而不是留一列破折号
        ev = self._run(2.0, acc=100.0, ur=70, median=1)
        self.assertTrue(ev["strengths"])
        self.assertTrue(ev["weaknesses"])
        self.assertIn("准确率 100.00%", " ".join(ev["strengths"]))

    def test_boundary_reform4_is_normal(self):
        # Reform 4 low = 3.6，是完整报告的下界
        self.assertTrue(self._run(3.59)["simple"])
        self.assertFalse(self._run(3.6)["simple"])

    def test_playalong_extends_to_reform4(self):
        # 跟打比简易报告宽一档：Reform 4 high = 4.4 仍开放，Reform 5 low = 4.6 不再开放
        for dan in (-2.0, 1.0, 3.0, 3.4, 3.6, 4.0, 4.4):
            with self.subTest(dan=dan):
                self.assertTrue(self._run(dan)["playalong"])
        self.assertFalse(self._run(4.6)["playalong"])

    def test_playalong_needs_a_dan(self):
        # 拿不到段位时不猜：宁可不给打，也不要把高段位玩家放进来
        self.assertFalse(self._run(None)["playalong"])

    def test_unknown_dan_is_not_simple(self):
        # 拿不到段位时不猜：宁可给完整报告，也不要把高段位玩家当新手
        self.assertFalse(self._run(None)["simple"])

    def test_tips_are_short_and_actionable(self):
        ev = self._run(2.0)
        tips = ev["advice"]
        self.assertGreaterEqual(len(tips), 3)
        self.assertLessEqual(len(tips), 4)
        self.assertEqual(tips[0]["title"], "先把打击音打开")
        # 简易版不该出现需要图表配合的段落定位或倍率按钮
        self.assertFalse([a for a in tips if a.get("timeRange") or a.get("rates") or a.get("fullMap")])

    def test_early_bias_asks_for_faster_scroll(self):
        tips = self._run(2.0, median=-18)["advice"]
        joined = " ".join(a["title"] + a["body"] for a in tips)
        self.assertIn("下落速度往上调", joined)
        self.assertIn("18 ms", joined)

    def test_late_bias_asks_for_slower_scroll(self):
        tips = self._run(2.0, median=21)["advice"]
        joined = " ".join(a["title"] + a["body"] for a in tips)
        self.assertIn("下落速度往下调", joined)

    def test_neutral_bias_has_no_scroll_tip(self):
        tips = self._run(2.0, median=2)["advice"]
        joined = " ".join(a["title"] for a in tips)
        self.assertNotIn("下落速度", joined)

    def test_perfect_run_pushes_to_harder_maps(self):
        # 100% 的局再劝人开打击音、固定键位就是答非所问
        tips = self._run(2.0, acc=100.0, ur=82, median=5)["advice"]
        titles = [a["title"] for a in tips]
        self.assertIn("这张图可以放掉了", titles)
        self.assertNotIn("先把打击音打开", titles)
        self.assertNotIn("固定一套键位", titles)
        self.assertIn("100.00%", tips[0]["body"])
        # 标题也不能还是「先把节奏和键位练出来」
        self.assertIn("能力之下", self._run(2.0, acc=100.0, ur=82)["headline"])
        self.assertIn("先把节奏", self._run(2.0, acc=88.4, ur=220)["headline"])

    def test_mid_run_focuses_on_stability(self):
        tips = self._run(2.0, acc=97.0, ur=120, median=2)["advice"]
        titles = [a["title"] for a in tips]
        self.assertIn("先把误差收小，再谈加难度", titles)
        self.assertNotIn("先把打击音打开", titles)
        self.assertIn("断连继续打，别重开", titles)

    def test_msd_fallback_marks_simple_before_estimate(self):
        # 分析接口返回时前端还没跑估算，这里用 MSD 兜底也能判成简易版
        payload = _payload(msd=12.0)
        payload["summary"] = {"accuracy": 85.0, "ur": 260, "medianDelta": 0,
                              "absMedian": 20, "errorRate": 12, "maxCombo": 60}
        ev = report.build_evaluation(payload)
        self.assertTrue(ev["simple"])


class ReportEvaluationRefactorTest(unittest.TestCase):
    """回归：总览评价重构（offset 方向、官方评级统一、亮点/短板、去重与一致性）。"""

    def test_universal_offset_direction_and_no_raw_markdown(self):
        # 打晚（+22ms）→ universal offset 往负调；打早（-22ms）→ 往正调
        late = report._advice_rhythm({"summary": {"medianDelta": 22.0, "ur": 90}}, 0.5)
        early = report._advice_rhythm({"summary": {"medianDelta": -22.0, "ur": 90}}, 0.5)
        self.assertIn("往负调", late["body"])
        self.assertIn("往正调", early["body"])
        self.assertNotIn("**", late["body"])
        self.assertNotIn("**", early["body"])

    def test_small_offset_above_ten_does_not_say_single_digit(self):
        adv = report._advice_rhythm({"summary": {"medianDelta": 13.5, "ur": 110}}, 0.5)
        self.assertNotIn("个位数", adv["body"])

    def test_official_grade_aligns_with_osu_rank(self):
        grade, desc = report._grade(99.80, 93.0, 0.35, {"rank": "S"})
        self.assertEqual(grade, "S")
        self.assertEqual(desc, "非常扎实")
        grade_ss, _ = report._grade(100.0, 70.0, 0.0, {"counts": {"perfect": 100, "great": 10}})
        self.assertEqual(grade_ss, "SS")

    def test_90_to_93_accuracy_is_weakness_not_strength(self):
        payload = _payload()
        payload.update({
            "summary": {"accuracy": 91.5, "ur": 150, "medianDelta": 1.0, "absMedian": 12.0,
                        "errorRate": 8.0, "maxCombo": 120},
            "beatmap": {"notes": 500, "difficulty": "Hard"},
            "categories": {"total": 40, "counts": {"ability": 30, "rhythm": 5, "distraction": 3, "slip": 2},
                           "share": {"ability": 0.75}, "profile": {"density_profile": []}},
        })
        ev = report.build_evaluation(payload, 8.0)
        self.assertNotIn("91.50%", " ".join(ev["strengths"]))
        self.assertIn("91.50%", " ".join(ev["weaknesses"]))

    def test_clean_run_headline_and_narrative_do_not_contradict(self):
        payload = _payload()
        payload.update({
            "accuracyV1": 99.80,
            "summary": {"accuracy": 99.80, "ur": 93, "medianDelta": -4.0, "absMedian": 6.0,
                        "errorRate": 0.35, "maxCombo": 2183, "rank": "S"},
            "beatmap": {"notes": 5092, "difficulty": "x0.9"},
            "sections": [{"index": 0, "acc": 99.8}, {"index": 1, "acc": 100.0}, {"index": 2, "acc": 99.7}],
            "categories": {"total": 18, "counts": {"ability": 16, "rhythm": 0, "distraction": 1, "slip": 1},
                           "share": {"ability": 0.89}, "profile": {"density_profile": []}},
        })
        ev = report.build_evaluation(payload, 12.0)
        self.assertEqual(ev["grade"], "S")
        joined = "\n".join(ev["paragraphs"])
        # 不能再说「主要卡在速度上」，也不能因 0.3% 落差写分段最差
        self.assertNotIn("主要卡在速度上", joined)
        self.assertNotIn("后段最差", joined)
        # 干净局节奏为主因时也不能拼出「这一局很干净，拍子没咬住」
        h_rhythm = report._headline("S", {"rhythm": 10, "ability": 1}, acc=98.8, total_flaws=11)
        self.assertNotIn("没咬住", h_rhythm)

    def test_hand_weakness_matches_column_side(self):
        # 右手失误率高（第 3/4 列），左手第 1 列就算偏差略高也不该出现「补右手（第 1 列最明显）」
        cols = [
            {"column": 0, "notes": 100, "errorRate": 0.08, "absMedian": 12.0},
            {"column": 1, "notes": 100, "errorRate": 0.01, "absMedian": 8.0},
            {"column": 2, "notes": 100, "errorRate": 0.07, "absMedian": 10.0},
            {"column": 3, "notes": 100, "errorRate": 0.07, "absMedian": 10.0},
        ]
        # 左手均失误率 4.5%，右手均失误率 7.0% → 弱侧是右手，最差列必须来自第 3 或 第 4 列
        _txt, weak = report._hand_sentence(cols)
        self.assertEqual(weak, "右手")
        worst = report._worst_column({"columnStats": cols}, side=weak)
        self.assertIsNotNone(worst)
        self.assertIn(worst["column"], (2, 3))

    def test_distraction_advice_filters_by_category_and_never_zero_seconds(self):
        # 最密簇全是 ability，只有 3 个分散的 distraction（间隔 300ms）
        payload = {
            "errors": (
                [{"t": 10000 + i * 100, "category": "ability"} for i in range(8)]
                + [{"t": 60000, "category": "distraction"},
                   {"t": 60150, "category": "distraction"},
                   {"t": 60300, "category": "distraction"}]
            )
        }
        adv = report._advice_distraction(payload, 0.3)
        self.assertIsNotNone(adv)
        self.assertIn("1:00", adv["title"])
        self.assertNotIn("0 秒内", adv["body"])
        self.assertIn("不到 1 秒", adv["body"])

    def test_fast_mode_does_not_attach_slow_hand_or_pattern_sub_items(self):
        payload = _payload(PROFILE, _timeline({5, 6}), msd=28.0)
        payload.update({
            "accuracyV1": 99.1,
            "summary": {"accuracy": 99.1, "ur": 80, "medianDelta": 0.0, "absMedian": 6.0, "errorRate": 1.0},
            "columnStats": [
                {"column": 0, "notes": 100, "errorRate": 0.01, "absMedian": 5.0},
                {"column": 1, "notes": 100, "errorRate": 0.01, "absMedian": 5.0},
                {"column": 2, "notes": 100, "errorRate": 0.06, "absMedian": 9.0},
                {"column": 3, "notes": 100, "errorRate": 0.05, "absMedian": 8.0},
            ],
            "patterns": [{"label": "Longjack", "notes": 80, "flaws": 10, "share": 15, "errorRate": 12.5, "lift": 3.0}],
            "categories": {"total": 12, "counts": {"ability": 10, "rhythm": 1, "distraction": 0, "slip": 1},
                           "share": {"ability": 0.83}, "profile": {"density_profile": PROFILE}},
        })
        ev = report.build_evaluation(payload, 12.0)
        self.assertEqual(len(ev["advice"]), 1)
        self.assertTrue(ev["advice"][0].get("fullMap"))
        self.assertNotIn("subs", ev["advice"][0])


if __name__ == "__main__":
    unittest.main()
