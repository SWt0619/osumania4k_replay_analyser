"""成长评估：折算规则、样本门槛、Malody 换算，以及老库升级不丢数据。"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import history, progress  # noqa: E402


def sess(dan, acc, skill=None, key="k"):
    return {
        "key": key, "played_at": "2026-10-01T20:00:00", "artist": "A", "title": "T",
        "difficulty": "D", "dan_value": dan, "accuracy": acc, "skill": skill,
    }


class PlayValueTest(unittest.TestCase):
    """96% 等于谱面段位本身，其余按对照表插值（不是直线）。"""

    def test_pass_line_equals_map_dan(self):
        self.assertAlmostEqual(progress.play_value(sess(7, 96.0)), 7.0)

    def test_curve_anchors(self):
        # 对照表上的点必须精确命中
        for acc, want in ((91, 5.0), (93, 6.0), (95, 6.7), (97, 7.3),
                          (98, 7.8), (99, 8.5), (100, 9.0)):
            self.assertAlmostEqual(progress.play_value(sess(7, acc)), want,
                                   msg="acc=%s" % acc)

    def test_curve_interpolates_between_anchors(self):
        # 94 落在 93(-1.0) 与 95(-0.3) 中间 → -0.65；98.5 落在 98(+0.8) 与 99(+1.5) 中间 → +1.15
        self.assertAlmostEqual(progress.play_value(sess(7, 94.0)), 6.35)
        self.assertAlmostEqual(progress.play_value(sess(7, 98.5)), 8.15)
        # 95.5 落在 95(-0.3) 与 96(0) 中间 → -0.15
        self.assertAlmostEqual(progress.play_value(sess(7, 95.5)), 6.85)

    def test_clamped_before_alpha(self):
        # Alpha（11 段）及以前用满对照表的 ±2
        self.assertAlmostEqual(progress.play_value(sess(11.0, 100.0)), 13.0)
        self.assertAlmostEqual(progress.play_value(sess(11.0, 91.0)), 9.0)

    def test_scaled_between_alpha_and_delta(self):
        # 上限缩到 1.5、下限仍是 2：正偏移 ×0.75，负偏移 ×1.0
        self.assertAlmostEqual(progress.play_value(sess(12.0, 100.0)), 13.5)
        self.assertAlmostEqual(progress.play_value(sess(12.0, 91.0)), 10.0)
        self.assertAlmostEqual(progress.play_value(sess(12.0, 98.0)), 12.6)

    def test_scaled_after_delta(self):
        # 上限 0.8、下限 1.5：正偏移 ×0.4，负偏移 ×0.75
        self.assertAlmostEqual(progress.play_value(sess(14.0, 100.0)), 14.8)
        self.assertAlmostEqual(progress.play_value(sess(14.0, 91.0)), 12.5)
        self.assertAlmostEqual(progress.play_value(sess(14.0, 99.0)), 14.6)

    def test_below_91_accuracy_is_dropped(self):
        # 91% 以下读不出"离下一段多远"，留在历史里但不进评估
        self.assertIsNone(progress.play_value(sess(7, 90.9)))
        self.assertAlmostEqual(progress.play_value(sess(7, 91.0)), 5.0)

    def test_missing_data_returns_none(self):
        self.assertIsNone(progress.play_value(sess(0, 96.0)))
        self.assertIsNone(progress.play_value(sess(7, 0)))
        self.assertIsNone(progress.play_value({}))


class EvaluateTest(unittest.TestCase):
    def test_hidden_below_25(self):
        rows = [sess(7, 96.0, key=str(i)) for i in range(24)]
        out = progress.evaluate(rows)
        self.assertFalse(out["overall"]["visible"])
        self.assertEqual(out["overall"]["need"], 1)
        self.assertIsNone(out["overall"]["dan"])

    def test_visible_and_preliminary_at_25(self):
        rows = [sess(7, 96.0, key=str(i)) for i in range(25)]
        out = progress.evaluate(rows)
        self.assertTrue(out["overall"]["visible"])
        self.assertTrue(out["overall"]["preliminary"])
        self.assertAlmostEqual(out["overall"]["dan"], 7.0)

    def test_stable_at_50(self):
        rows = [sess(7, 96.0, key=str(i)) for i in range(50)]
        self.assertFalse(progress.evaluate(rows)["overall"]["preliminary"])

    def test_uses_best_50_only(self):
        rows = [sess(7, 96.0 + i * 0.1, key=str(i)) for i in range(60)]
        out = progress.evaluate(rows)
        # 好成绩都在后面：最好的 50 局是 i=10..59
        values = sorted((progress.play_value(r) for r in rows), reverse=True)[:50]
        got = out["overall"]["dan"]
        # 加权平均（峰值偏上）一定落在"算术平均"和"最高那局"之间
        self.assertGreater(got, round(sum(values) / 50, 2))
        self.assertLess(got, max(values))

    def test_weighted_favours_higher_plays(self):
        # 50 局从 8.85 均匀排到 11.30：算术平均 10.075，加权后应更高
        rows = [sess(8.85 + i * 0.05, 96.0, key=str(i)) for i in range(50)]
        out = progress.evaluate(rows)
        self.assertGreater(out["overall"]["dan"], 10.07)
        self.assertLess(out["overall"]["dan"], 10.6)

    def test_skill_gate_at_five(self):
        rows = [sess(7, 96.0, skill="jack", key=str(i)) for i in range(5)]
        out = progress.evaluate(rows)
        self.assertTrue(out["skills"]["jack"]["visible"])
        self.assertTrue(out["skills"]["jack"]["preliminary"])
        self.assertFalse(out["skills"]["speed"]["visible"])

    def test_skill_uses_best_ten(self):
        rows = [sess(7, 92.0 + i * 0.5, skill="tech", key=str(i)) for i in range(12)]
        out = progress.evaluate(rows)
        self.assertEqual(out["skills"]["tech"]["used"], 10)

    def test_payload_carries_plays_for_cards(self):
        """页面要摊开每一局，所以接口得把 50 局（练法 10 局）都带上。"""
        rows = [sess(7, 92.0 + i * 0.1, key=str(i)) for i in range(60)]
        out = progress.evaluate(rows)
        self.assertEqual(len(out["overall"]["plays"]), 50)
        values = [p["value"] for p in out["overall"]["plays"]]
        self.assertEqual(values, sorted(values, reverse=True))

    def test_skill_plays_payload(self):
        rows = [sess(7, 96.0, skill="tech", key=str(i)) for i in range(12)]
        out = progress.evaluate(rows)
        self.assertEqual(len(out["skills"]["tech"]["plays"]), 10)
        self.assertEqual(out["skills"]["jack"]["plays"], [])


class TargetTest(unittest.TestCase):
    def test_gap_and_progress(self):
        rows = [sess(7, 96.0, key=str(i)) for i in range(25)]
        out = progress.evaluate(rows, {"dan": 7.0, "type": "reform", "value": 7})
        self.assertEqual(out["target"]["dan"], 8)
        self.assertAlmostEqual(out["target"]["gap"], 1.0)
        self.assertEqual(out["target"]["progress"], 0.0)
        self.assertEqual(out["target"]["status"], "far")

    def test_ready_when_close(self):
        rows = [sess(7.9, 96.0, key=str(i)) for i in range(25)]
        out = progress.evaluate(rows, {"dan": 7.0})
        self.assertEqual(out["target"]["status"], "ready")
        self.assertGreater(out["target"]["progress"], 0.8)

    def test_no_profile_no_target(self):
        rows = [sess(7, 96.0, key=str(i)) for i in range(25)]
        self.assertEqual(progress.evaluate(rows)["target"], {})


class OwnerFilterTest(unittest.TestCase):
    """只有本人的成绩进评估：别人打的、认不出玩家的都不算。"""

    def _rows(self):
        rows = []
        for i in range(25):
            s = sess(7, 96.0, key="mine%d" % i)
            s["is_me"] = 1
            s["player"] = "Renjie Lan"
            rows.append(s)
        other = sess(9, 99.0, key="other")
        other["is_me"] = 0
        other["player"] = "Someone Else"
        rows.append(other)
        ghost = sess(8, 98.0, key="ghost")
        ghost["is_me"] = None
        ghost["player"] = ""
        rows.append(ghost)
        return rows

    def test_others_excluded_from_estimate(self):
        out = progress.evaluate(self._rows(), {"dan": 7.0, "player": "Renjie Lan"})
        self.assertEqual(out["count"], 25)
        self.assertAlmostEqual(out["overall"]["dan"], 7.0)   # 别人的 9.5 段没被算进来
        self.assertEqual(out["owner"]["others"], 1)
        self.assertEqual(out["owner"]["unknown"], 1)

    def test_without_player_name_nothing_is_filtered(self):
        out = progress.evaluate(self._rows())
        self.assertEqual(out["count"], 27)
        self.assertEqual(out["owner"]["others"], 0)


class PlayerIdentityTest(unittest.TestCase):
    """填了名字之后，历史里的每一局要立刻按名字重新归属。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="owner_")
        self.path = os.path.join(self.tmp, "history.db")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _payload(self, md5, player):
        return {
            "ok": True,
            "version": "1.6.0",
            "replay": {"replayMd5": md5, "beatmapMd5": "b", "rate": 1.0, "player": player,
                       "mods": "", "score": 1, "date": "2026-10-01 20:00"},
            "beatmap": {"artist": "A", "title": "T", "difficulty": "D"},
            "summary": {"accuracy": 97.0, "ur": 100.0, "maxCombo": 10, "counts": {}},
            "msd": {"overall": 24.0, "skillsets": {}},
            "patternShare": [{"key": "tech", "label": "技术", "share": 80}],
        }

    def test_set_player_recomputes_history(self):
        history.record(self._payload("m1", "Renjie Lan"), self.path)
        history.record(self._payload("m2", "Other Guy"), self.path)
        out = history.set_player("renjie lan", self.path)   # 大小写不影响
        self.assertEqual(out["mine"], 1)
        self.assertEqual(out["others"], 1)

    def test_unknown_player_stays_unknown(self):
        history.record(self._payload("m3", ""), self.path)
        out = history.set_player("Renjie Lan", self.path)
        self.assertEqual(out["mine"], 0)
        self.assertEqual(out["unknown"], 1)

    def test_empty_name_clears_flags(self):
        history.record(self._payload("m4", "Renjie Lan"), self.path)
        history.set_player("Renjie Lan", self.path)
        out = history.set_player("", self.path)
        self.assertEqual(out["mine"], 0)
        self.assertEqual(out["unknown"], 1)

    def test_reimport_fills_missing_player(self):
        """老记录没存名字时，重新导入同一份回放能把名字补上。"""
        history.record(self._payload("m5", ""), self.path)
        history.record(self._payload("m5", "Renjie Lan"), self.path)   # 同一份，被去重
        row = history.recent(1, self.path)[0]
        self.assertEqual(row["player"], "Renjie Lan")


class LadderTest(unittest.TestCase):
    """目标永远是阶梯上的上一格：Delta 之后是 Epsilon，Epsilon 之后是 Zeta。"""

    def test_greek_rungs(self):
        # Alpha 起 1 段一跳：Delta(14) → Epsilon(15) → Zeta(16) → Eta(17)
        self.assertEqual(progress.next_rung(14.0), (15, "Epsilon"))
        self.assertEqual(progress.next_rung(15.0), (16, "Zeta"))
        self.assertEqual(progress.next_rung(16.0), (17, "Eta"))
        self.assertIsNone(progress.next_rung(17.0))

    def test_normal_rungs(self):
        self.assertEqual(progress.next_rung(7.0), (8, "8 段"))
        self.assertEqual(progress.next_rung(7.4), (8, "8 段"))

    def test_target_from_profile(self):
        rows = [sess(14.0, 96.0, key=str(i)) for i in range(25)]
        out = progress.evaluate(rows, {"dan": 14.0})
        self.assertEqual(out["target"]["label"], "Epsilon")
        self.assertTrue(out["target"]["beyond"])
        self.assertTrue(out["beyond"])

    def test_beyond_delta_flag(self):
        rows = [sess(13.0, 96.0, key=str(i)) for i in range(25)]
        out = progress.evaluate(rows, {"dan": 13.0})
        self.assertEqual(out["target"]["label"], "Delta")
        self.assertFalse(out["target"]["beyond"])


class MapClassFilterTest(unittest.TestCase):
    """LN 与 Hybrid 不进评估：准确率口径和 96% 过段线不是一回事。"""

    def _rows(self):
        rows = []
        for i in range(25):
            s = sess(7, 96.0, key="rc%d" % i)
            s["map_class"] = "rc"
            rows.append(s)
        for cls in ("ln", "hybrid"):
            s = sess(9, 99.0, key=cls)
            s["map_class"] = cls
            rows.append(s)
        return rows

    def test_ln_and_hybrid_excluded(self):
        out = progress.evaluate(self._rows())
        self.assertEqual(out["count"], 25)
        self.assertEqual(out["filters"]["lnHybrid"], 2)
        self.assertAlmostEqual(out["overall"]["dan"], 7.0)

    def test_missing_class_treated_as_rc(self):
        s = sess(7, 96.0, key="legacy")
        s.pop("map_class", None)
        out = progress.evaluate([s])
        self.assertEqual(out["count"], 1)

    def test_rc_subclass_still_counts_as_rc(self):
        """老库把 RC 的细类（stack/spam/tech/cut）直接存进了 map_class。

        只认 "rc" 的话，这些正经 RC 图会被当成 LN/Hybrid 排除掉。
        """
        rows = [sess(7, 96.0, key=str(i)) for i in range(4)]
        for s, cls in zip(rows, ("stack", "spam", "tech", "cut")):
            s["map_class"] = cls
        out = progress.evaluate(rows)
        self.assertEqual(out["count"], 4)
        self.assertEqual(out["filters"]["lnHybrid"], 0)


class MalodyTest(unittest.TestCase):
    """Malody 段位换算走段位谱实测，不再掺体感对照。"""

    def test_regular_reads_from_measured_table(self):
        conv = progress.malody_to_reform(8)
        self.assertTrue(conv)
        self.assertTrue(conv["measured"])
        self.assertAlmostEqual(conv["dan"], progress._MALODY_MEASURED[8]["dan"], places=2)

    def test_extra_also_measured(self):
        conv = progress.malody_to_reform(12)          # Extra 2
        self.assertTrue(conv)
        self.assertTrue(conv["measured"])
        self.assertGreater(conv["dan"], progress.malody_to_reform(10)["dan"])

    def test_measured_levels_are_monotonic(self):
        # 段位谱一张比一张难：读数要是往回走，选择器上的高低就说不通了
        prev = None
        for key in sorted(progress._MALODY_MEASURED):
            value = progress._MALODY_MEASURED[key]["dan"]
            if prev is not None:
                self.assertGreaterEqual(value, prev - 1e-9, "第 %d 段的读数低于前一段" % key)
            prev = value

    def test_labels_name_the_series(self):
        self.assertEqual(progress.malody_label(3), "Regular 3")
        self.assertEqual(progress.malody_label(14), "Extra 4")
        self.assertEqual(progress.malody_label(20), "Extra Final")

    def test_unknown_value(self):
        self.assertEqual(progress.malody_to_reform(99), {})


class HistoryMigrationTest(unittest.TestCase):
    """老版本建的库，升级后要能直接读写，历史一局都不能丢。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hist_")
        self.path = os.path.join(self.tmp, "history.db")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_old_db(self):
        conn = sqlite3.connect(self.path)
        conn.executescript(history.SCHEMA)   # 旧结构：只有原始字段
        conn.commit()
        conn.close()

    def _payload(self):
        return {
            "ok": True,
            "version": "1.6.0",
            "replay": {"replayMd5": "abc123", "beatmapMd5": "def456", "rate": 1.0,
                       "mods": "", "score": 900000, "date": "2026-10-01 20:00"},
            "beatmap": {"artist": "A", "title": "T", "difficulty": "D"},
            "summary": {"accuracy": 97.5, "ur": 120.0, "maxCombo": 500,
                        "counts": {"perfect": 500}},
            "msd": {"overall": 24.9, "skillsets": {}},
            "patternShare": [{"key": "stack", "label": "叠", "share": 70},
                             {"key": "cut", "label": "切", "share": 30}],
        }

    def test_old_db_gains_new_columns(self):
        self._make_old_db()
        warm = history.warmup(self.path)
        self.assertTrue(warm["ok"])
        self.assertEqual(warm["sessions"], 0)
        self.assertGreaterEqual(warm["columns"], 24)

    def test_record_fills_dan_and_skill(self):
        self._make_old_db()
        self.assertTrue(history.record(self._payload(), self.path))
        row = history.recent(1, self.path)[0]
        self.assertAlmostEqual(row["dan_value"], 8.25, delta=0.15)
        self.assertEqual(row["skill"], "jack")

    def test_duplicate_replay_keeps_first(self):
        self._make_old_db()
        self.assertTrue(history.record(self._payload(), self.path))
        self.assertFalse(history.record(self._payload(), self.path))
        self.assertEqual(history.stats(self.path)["sessions"], 1)



class DanLabelTest(unittest.TestCase):
    """成长页「当前定位」的写法：INTRO 与 10 段这两个边界曾经写错。"""

    def test_intro_labels(self):
        from app.core.progress import dan_label
        self.assertEqual(dan_label(-3), "INTRO-1")      # 下拉里的 INTRO-1，不能叫"INTRO 以下"
        self.assertEqual(dan_label(-2), "INTRO-2")
        self.assertEqual(dan_label(-1), "INTRO-3")
        self.assertEqual(dan_label(-4), "INTRO 以下")
        self.assertEqual(dan_label(-2.99), "INTRO-1")

    def test_ten_dan_and_extra(self):
        from app.core.progress import dan_label
        self.assertEqual(dan_label(10.0), "10 段")      # 早先掉进 extra 分支成了"10.0 段"
        self.assertEqual(dan_label(9.96), "10 段")
        self.assertEqual(dan_label(10.4), "10.4 段")
        self.assertEqual(dan_label(11.0), "Alpha")
        self.assertEqual(dan_label(18), "Eta 以上")

class DedupeTest(unittest.TestCase):
    """同一张谱面只算最好的一局。

    以前只要换个回放就能把同一张图再算一遍，一张拿手的图反复刷，最好 50 局里能塞进
    十几条同样的成绩，段位就被"重复次数"堆上去了 —— 与 B50 的设计初衷不符。
    """

    @staticmethod
    def _row(dan, acc, md5, key, skill=None):
        row = sess(dan, acc, key=key, skill=skill)
        row["beatmap_md5"] = md5
        return row

    def test_same_map_keeps_best(self):
        rows = [self._row(7.0, 96.0, "m1", "a"), self._row(9.0, 96.0, "m1", "b")]
        out = progress.evaluate(rows)
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["filters"]["duplicates"], 1)
        plays = out["overall"]["plays"]
        self.assertEqual(len(plays), 1)
        self.assertEqual(plays[0]["dan"], 9.0)   # 留的是更好的那局

    def test_distinct_maps_both_count(self):
        rows = [self._row(7.0, 96.0, "m1", "a"), self._row(8.0, 96.0, "m2", "b")]
        out = progress.evaluate(rows)
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["filters"]["duplicates"], 0)

    def test_missing_md5_is_not_merged(self):
        # 老记录可能没存谱面 MD5：分不清是不是同一张，就不能硬合并
        rows = [sess(7.0, 96.0, key="a"), sess(8.0, 96.0, key="b")]
        out = progress.evaluate(rows)
        self.assertEqual(out["count"], 2)

    def test_farming_one_map_cannot_fill_the_sample(self):
        # 同一张图打 60 遍：只算 1 张，离 25 张的门槛还很远
        rows = [self._row(9.0, 96.0, "farm", "k%d" % i) for i in range(60)]
        out = progress.evaluate(rows)
        self.assertEqual(out["count"], 1)
        self.assertFalse(out["overall"]["visible"])

    def test_skill_b10_deduped_too(self):
        rows = [self._row(8.0, 96.0, "same", "s%d" % i, skill="jack") for i in range(6)]
        out = progress.evaluate(rows)
        self.assertEqual(out["skills"]["jack"]["count"], 1)
        self.assertFalse(out["skills"]["jack"]["visible"])


def ln_sess(ln_dan, acc, cls="ln", md5=None, key="ln", rate=1.0):
    """LN 专区用的记录：面条段位 + 准确率，不带 RC 的 dan_value。"""
    return {
        "key": key, "played_at": "2026-10-01T20:00:00", "artist": "A", "title": "T",
        "difficulty": "D", "map_class": cls, "ln_dan_value": ln_dan,
        "accuracy_v2": acc, "beatmap_md5": md5 or (key + "-md5"), "is_me": 1,
        "rate": rate,
    }


class LnPlayValueTest(unittest.TestCase):
    """LN 专区：v2 口径以 97% 为基准，上下限固定 ±1.5 段。"""

    def test_pass_line_equals_map_dan(self):
        self.assertAlmostEqual(progress.ln_play_value(ln_sess(6.0, 97.0)), 6.0)

    def test_bounds_are_exactly_one_and_half(self):
        # 91 正好扣满、100 正好加满：这两个端点决定了「±1.5」的承诺
        self.assertAlmostEqual(progress.ln_play_value(ln_sess(6.0, 91.0)), 4.5)
        self.assertAlmostEqual(progress.ln_play_value(ln_sess(6.0, 100.0)), 7.5)

    def test_below_floor_is_rejected(self):
        self.assertIsNone(progress.ln_play_value(ln_sess(6.0, 90.9)))

    def test_missing_ln_dan_is_rejected(self):
        self.assertIsNone(progress.ln_play_value(ln_sess(0, 98.0)))

    def test_curve_is_steeper_near_full(self):
        # 99→100 涨 0.6，97→98 只涨 0.375：越靠近满分越难涨
        near = progress.ln_play_value(ln_sess(6.0, 100.0)) - progress.ln_play_value(ln_sess(6.0, 99.0))
        low = progress.ln_play_value(ln_sess(6.0, 98.0)) - progress.ln_play_value(ln_sess(6.0, 97.0))
        self.assertGreater(near, low)


class LnScopeTest(unittest.TestCase):
    """LN 专区只收 LN / Hybrid，和常规 B50 各算各的。"""

    def test_rc_sessions_stay_out(self):
        # 分类过滤发生在 _ln_sessions：RC 记录一条都不该进 LN 专区
        kept, others, unknown = progress._ln_sessions([sess(7, 99.0)], "me")
        self.assertEqual((kept, others, unknown), ([], 0, 1))

    def test_ln_and_hybrid_both_count(self):
        rows, *_ = progress._ln_play_rows([
            ln_sess(6.0, 97.0, cls="ln", md5="a"),
            ln_sess(7.0, 98.0, cls="hybrid", md5="b"),
        ])
        self.assertEqual(len(rows), 2)
        # 按折合值降序
        self.assertGreater(rows[0]["value"], rows[1]["value"])

    def test_same_beatmap_keeps_best(self):
        rows, _, dup, _ = progress._ln_play_rows([
            ln_sess(6.0, 97.0, md5="same"),
            ln_sess(6.0, 99.0, md5="same"),
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(dup, 1)
        self.assertAlmostEqual(rows[0]["acc"], 99.0)

    def test_same_map_different_rate_is_not_merged(self):
        # 同一张图开 HT 与 1.0× 是两个难度：按 MD5 合并会把开 HT 那局直接丢掉
        rows, _, dup, _ = progress._ln_play_rows([
            ln_sess(13.0, 91.3, md5="same", rate=0.75),
            ln_sess(17.0, 96.6, md5="same", rate=1.0),
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual(dup, 0)

    def test_missing_ln_dan_is_counted_not_dropped_silently(self):
        rows, _, _, no_dan = progress._ln_play_rows([ln_sess(0, 98.0)])
        self.assertEqual(rows, [])
        self.assertEqual(no_dan, 1)

    def test_evaluate_returns_ln_block(self):
        out = progress.evaluate(
            [ln_sess(6.0, 97.0, md5="a"), ln_sess(6.0, 98.0, md5="b")],
            {"player": "me"},
        )
        ln = out["ln"]
        self.assertEqual(ln["count"], 2)
        self.assertFalse(ln["visible"])          # 门槛 10 局
        self.assertEqual(ln["need"], 8)
        self.assertAlmostEqual(ln["passAcc"], 97.0)
        self.assertAlmostEqual(ln["span"], 1.5)
        # LN 记录不进常规 B50
        self.assertEqual(out["count"], 0)
        self.assertEqual(out["filters"]["lnHybrid"], 2)


class MalodyViewTest(unittest.TestCase):
    """Malody 体系：档位名用 Malody 自己的，进度按离下一档的距离算。"""

    def test_extra4_boundary(self):
        # 12.98 落在 Extra 4（12.66）与 Extra 5（13.00）之间，差 0.02
        hit = progress.malody_view(12.98)
        self.assertEqual(hit["label"], "Extra 4")
        self.assertEqual(hit["next"], "Extra 5")
        self.assertAlmostEqual(hit["gap"], 0.02)
        self.assertAlmostEqual(hit["progress"], 0.941, places=3)

    def test_exact_boundary_belongs_to_next(self):
        # 13.00 正好是 Extra 5 的实测值，应该算进 Extra 5 而不是卡在 Extra 4 的 100%
        hit = progress.malody_view(13.0)
        self.assertEqual(hit["label"], "Extra 5")

    def test_below_lowest_level(self):
        hit = progress.malody_view(11.0)
        self.assertEqual(hit["gap"] > 0, True)
        self.assertEqual(hit["progress"], 0.0)

    def test_only_returned_for_malody_profile(self):
        # 没有任何成绩时算不出综合段位，Malody 视图也留空
        self.assertEqual(progress.evaluate([], {"player": "me", "type": "malody"})["malody"], {})
        sessions = [sess(12.0, 97.0, key="a")]
        self.assertEqual(progress.evaluate(sessions, {"player": "me", "type": "reform"})["malody"], {})


if __name__ == "__main__":
    unittest.main()
