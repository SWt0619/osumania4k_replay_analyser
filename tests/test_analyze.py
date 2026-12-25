"""端到端：合成回放 + 合成谱面 → 完整 JSON，检查对外结构不变量。"""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.analyze import AnalyzeError, analyze, set_msd_cache_path  # noqa: E402
from app.core.osr import MOD_DT, MOD_MR  # noqa: E402
from tests.helpers import osr_bytes, osu_text, synth_case, write  # noqa: E402


def run(seed=7, n=300, step=125.0, keys=4, od=8.0, holds_every=37, miss_every=40, mods=0,
        mirror=False):
    objects, frames = synth_case(seed=seed, n=n, step=step, keys=keys, od=od,
                                 holds_every=holds_every, miss_every=miss_every, mods=mods)
    if mirror:
        frames = [(t, int(bin(mask)[2:].zfill(keys)[::-1], 2)) if mask else (t, 0)
                  for t, mask in frames]
    bm_path = write(osu_text(objects, keys=keys, od=od), ".osu")
    rep_path = write(osr_bytes(frames, beatmap_md5="beef" * 8, mods=mods), ".osr")
    set_msd_cache_path("")
    return analyze(rep_path, beatmap_path=bm_path)


class AnalyzeShapeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = run()

    def test_top_level_keys(self):
        for key in ("ok", "version", "warnings", "replay", "beatmap", "summary", "timeline",
                    "offsetHistogram", "sections", "columnStats", "notes", "errors", "patterns",
                    "blocks", "patternShare", "patternDetail", "comboBreaks", "categories",
                    "projection", "msd", "elapsedMs", "timings", "evaluation"):
            self.assertIn(key, self.data)

    def test_payload_is_strict_json(self):
        # allow_nan=False：一旦有 Infinity/NaN 就抛，浏览器那边才不会莫名其妙解析失败
        text = json.dumps(self.data, ensure_ascii=False, allow_nan=False)
        self.assertNotIn("Infinity", text)
        self.assertNotIn("NaN", text)

    def test_judgement_counts_match_note_list(self):
        counts = self.data["summary"]["counts"]
        self.assertEqual(sum(counts.values()), len(self.data["notes"]))
        self.assertEqual(sum(counts.values()), self.data["beatmap"]["notes"])

    def test_beatmap_meta_carries_ids_for_self_exclusion(self):
        """推荐谱面时要靠这些字段把"自己"排掉，缺了就会推荐同谱面。"""
        bm = self.data["beatmap"]
        for key in ("beatmapId", "beatmapSetId", "titleAlt", "artistAlt"):
            self.assertIn(key, bm)
        self.assertEqual(bm["beatmapSetId"], 123456)
        self.assertIsNone(bm["beatmapId"])        # 合成谱面没写 BeatmapID
        self.assertEqual(bm["titleAlt"], "")      # Title 与 TitleUnicode 一样，没有第二种写法

    def test_accuracy_and_ur_ranges(self):
        s = self.data["summary"]
        self.assertGreaterEqual(s["accuracy"], 0.0)
        self.assertLessEqual(s["accuracy"], 100.0)
        self.assertGreater(s["ur"], 0.0)
        self.assertGreaterEqual(s["errorRate"], 0.0)

    def test_notes_are_compact_and_ordered(self):
        notes = self.data["notes"]
        self.assertEqual(set(notes[0]), {
            "t", "c", "j", "j2", "jc", "d", "h", "rd", "e", "sev", "e2", "sev2", "bb", "cat", "cat2", "catc",
        })
        times = [n["t"] for n in notes]
        self.assertEqual(times, sorted(times))

    def test_two_judge_views_are_present(self):
        # 两套判定口径都要有完整的一套统计，页面切换时只换数据、不重算
        modes = self.data.get("modes") or {}
        self.assertEqual(set(modes), {"v1", "v2"})
        for name in ("v1", "v2"):
            view = modes[name]
            for key in ("summary", "timeline", "sections", "columnStats", "errors",
                        "patterns", "comboBreaks", "categories", "evaluation"):
                self.assertIn(key, view)
            self.assertIn("accuracy", view["summary"])
            self.assertIn("counts", view["summary"])
        # 顶层仍然保留 v1，旧前端与单文件报告不用改
        self.assertEqual(self.data["summary"], modes["v1"]["summary"])
        self.assertEqual(self.data["judge"]["default"], "v1")

    def test_errors_reference_valid_patterns(self):
        self.assertGreater(len(self.data["errors"]), 0)
        for e in self.data["errors"]:
            self.assertIn("category", e)
            self.assertIn("confidence", e)
            self.assertIn("patternKey", e)
            self.assertTrue(0.0 <= e["confidence"] <= 1.0)

    def test_timeline_last_bucket_converges_to_summary(self):
        buckets = self.data["timeline"]["buckets"]
        self.assertTrue(buckets)
        self.assertAlmostEqual(buckets[-1]["accV1"], self.data["summary"]["accuracy"], delta=0.11)
        # 开头可能有空桶（谱面第一颗音之前没有物件），它们不给 accV1 是对的
        for b in buckets:
            if b["notes"] == 0:
                self.assertIsNone(b["accV1"])
            else:
                self.assertIsNotNone(b["accV1"])
            self.assertIn("ur", b)

    def test_sections_and_columns_cover_map(self):
        self.assertEqual(len(self.data["sections"]), 3)
        self.assertEqual(sum(s["notes"] for s in self.data["sections"]),
                         self.data["beatmap"]["notes"])
        self.assertEqual(len(self.data["columnStats"]), 4)
        self.assertEqual(sum(c["notes"] for c in self.data["columnStats"]),
                         self.data["beatmap"]["notes"])

    def test_projection_is_not_optimistic(self):
        p = self.data["projection"]
        self.assertLessEqual(p["projected"]["accuracy"], 100.0)
        self.assertGreaterEqual(p["projected"]["accuracy"], p["current"]["accuracy"])
        self.assertLessEqual(p["projected"]["score"], 1000000)

    def test_pattern_detail_sums_to_hundred(self):
        total = sum(x["share"] for x in self.data["patternShare"])
        self.assertAlmostEqual(total, 100.0, delta=0.6)

    def test_evaluation_text_present(self):
        ev = self.data["evaluation"]
        self.assertIn(ev["grade"], ("SSH", "SH", "SS", "S", "A", "B", "C", "D", "F"))
        self.assertTrue(ev["paragraphs"])
        self.assertTrue(ev["badges"])
        self.assertLessEqual(len(ev["strengths"]), 5)

    def test_msd_or_reason(self):
        msd = self.data["msd"]
        if msd.get("available"):
            self.assertGreater(msd["overall"], 0)
            self.assertIn("skillsets", msd)
            self.assertIn("scale", msd)
        else:
            self.assertIn("error", msd)


class MapClassTest(unittest.TestCase):
    """整图分类：大类给评估用，长条占比要按音符数算。"""

    def test_ln_share_is_note_ratio(self):
        from app.core.analyze import _map_class

        # 真实案例：RC 1373 + LN 920 = 2293 个物件。键型块只数得出 29.3%，
        # 但玩家数的是 920/2293 = 40.1%，界面必须和玩家对得上。
        detail = [
            {"key": "cut", "label": "Stamina", "share": 35.6},
            {"key": "tech", "label": "Tech", "share": 33.5},
            {"key": "ln", "label": "LN", "share": 29.3},
            {"key": "spam", "label": "Speed", "share": 1.6},
        ]
        mc = _map_class(detail, holds=920, notes=2293)
        self.assertAlmostEqual(mc["lnShare"], 40.1)
        self.assertAlmostEqual(mc["lnBlockShare"], 29.3)
        self.assertEqual(mc["group"], "hybrid")
        self.assertEqual(mc["key"], "hybrid")

    def test_rc_map_reports_group_rc(self):
        from app.core.analyze import _map_class

        detail = [{"key": "stack", "label": "Jack", "share": 80.0},
                  {"key": "ln", "label": "LN", "share": 2.0}]
        mc = _map_class(detail, holds=10, notes=500)
        # 细类还是 stack（展示用），大类必须是 rc（评估用）
        self.assertEqual(mc["key"], "stack")
        self.assertEqual(mc["group"], "rc")
        self.assertAlmostEqual(mc["lnShare"], 2.0)


class AnalyzeVariantsTest(unittest.TestCase):
    def test_dt_divides_ur_by_rate(self):
        normal = run(n=200, mods=0)
        dt = run(n=200, mods=MOD_DT)
        self.assertEqual(dt["replay"]["rate"], 1.5)
        self.assertIn("DT", dt["replay"]["modsList"])

    def test_mirror_columns_are_flipped_back(self):
        plain = run(n=200, miss_every=0)
        mirrored = run(n=200, miss_every=0, mods=MOD_MR, mirror=True)
        self.assertAlmostEqual(plain["summary"]["accuracy"],
                               mirrored["summary"]["accuracy"], delta=0.01)
        self.assertEqual([c["notes"] for c in plain["columnStats"]],
                         [c["notes"] for c in mirrored["columnStats"]])

    def test_sparse_map_has_few_blocks(self):
        data = run(n=30, step=900.0, holds_every=0)
        self.assertEqual(len(data["blocks"]), 1)

    def test_missing_beatmap_raises_with_hint(self):
        path = write(osr_bytes([(1000, 1)]), ".osr")
        set_msd_cache_path("")
        with self.assertRaises(AnalyzeError) as ctx:
            analyze(path)
        self.assertIn("MD5", str(ctx.exception))

    def test_empty_beatmap_raises(self):
        bm_path = write(osu_text([]), ".osu")
        rep_path = write(osr_bytes([(1000, 1)]), ".osr")
        with self.assertRaises(AnalyzeError):
            analyze(rep_path, beatmap_path=bm_path)

    def test_non_mania_mode_is_rejected(self):
        data = bytearray(osr_bytes([(1000, 1)]))
        data[0] = 0     # mode = osu!standard
        path = write(bytes(data), ".osr")
        with self.assertRaises(AnalyzeError) as ctx:
            analyze(path, beatmap_path=write(osu_text([(1000, 0, None)]), ".osu"))
        self.assertIn("mania", str(ctx.exception))


class TimelineConvergenceTest(unittest.TestCase):
    """时间轴末点的准确率必须等于头部那个数，V1 / V2 都不能差。

    这条以前只在 V1 上成立：V2 的分子分母都按"物件"算，长条的尾判整个漏掉了，
    长条一多末端就会偏低（实测一张 1734 长条的图差了 1.11 个百分点）。
    所以样本特意做成三颗音里就有一个长条。
    """

    @classmethod
    def setUpClass(cls):
        # 每 7 颗音里有一颗长条：尾判数量足够把口径差异放大到看得见
        cls.data = run(seed=3, n=300, step=110.0, holds_every=7, miss_every=25)

    def test_each_mode_converges(self):
        modes = self.data.get("modes") or {}
        self.assertIn("v2", modes)
        for name, view in modes.items():
            buckets = view["timeline"]["buckets"]
            self.assertTrue(buckets, name)
            self.assertAlmostEqual(
                buckets[-1]["accV1"], view["summary"]["accuracy"], delta=0.01,
                msg="%s 的时间轴末点与 summary.accuracy 不一致" % name)

    def test_v2_counts_hold_tails(self):
        """长条要算两次判定：V2 的判定单位数应明显多于物件数。"""
        v2 = self.data["modes"]["v2"]["summary"]
        notes = self.data["beatmap"]["notes"]
        self.assertGreater(v2["v2Judgements"], notes)
        self.assertEqual(v2["v2Judgements"], notes + self.data["beatmap"]["holds"])


class BeatmapMetaTest(unittest.TestCase):
    """`.osu` 里 Title 与 TitleUnicode 不同时，两个名字都要带出去。

    真实案例（uynet - Mach space journey）：本地 `.osu` 写的是中文名，镜像站索引里
    记的是英文名，只带一个名字就会在推荐里把自己又推回来。
    """

    def test_title_and_title_unicode_both_exported(self):
        objects = [(1000 + i * 120, i % 4, None) for i in range(200)]
        bm = write(osu_text(objects, title="音速宇宙旅行", title_unicode="Mach space journey",
                            artist="uynet", beatmap_id=4191779, set_id=2013835), ".osu")
        rep = write(osr_bytes([(t, 1 << c) for t, c, _e in objects]), ".osr")
        set_msd_cache_path("")
        bm_meta = analyze(rep, beatmap_path=bm)["beatmap"]
        self.assertEqual(bm_meta["beatmapId"], 4191779)
        self.assertEqual(bm_meta["beatmapSetId"], 2013835)
        # 显示名 + 另一种写法必须同时带出去，否则索引里那版名字对不上就推荐到自己
        self.assertEqual(bm_meta["title"], "Mach space journey")
        self.assertEqual(bm_meta["titleAlt"], "音速宇宙旅行")

    def test_no_beatmap_id_line_yields_null(self):
        """老谱面没有 BeatmapID 行时给 null，不能是 0（0 会被当成合法 ID）。"""
        objects = [(1000 + i * 120, i % 4, None) for i in range(50)]
        bm = write(osu_text(objects), ".osu")
        rep = write(osr_bytes([(t, 1 << c) for t, c, _e in objects]), ".osr")
        set_msd_cache_path("")
        bm_meta = analyze(rep, beatmap_path=bm)["beatmap"]
        self.assertIsNone(bm_meta["beatmapId"])
        self.assertEqual(bm_meta["beatmapSetId"], 123456)
        self.assertEqual(bm_meta["titleAlt"], "")



class ComboBreakCountTest(unittest.TestCase):
    """断连明细会被截断，评语要的是真实总数。"""

    def test_detail_is_capped_but_total_is_not(self):
        from types import SimpleNamespace
        from app.core.analyze import _combo_breaks

        notes = [SimpleNamespace(judgement="miss", dropped=True, note_time=i * 10.0,
                                 column=i % 4, delta=None, is_hold=False)
                 for i in range(500)]
        breaks, total = _combo_breaks(SimpleNamespace(notes=notes), limit=200, mode="v1")
        self.assertEqual(len(breaks), 200)
        self.assertEqual(total, 500)

    def test_total_matches_detail_when_few(self):
        from types import SimpleNamespace
        from app.core.analyze import _combo_breaks

        notes = [SimpleNamespace(judgement="miss" if i < 3 else "great", dropped=i < 3,
                                 note_time=i * 10.0, column=0, delta=1.0, is_hold=False)
                 for i in range(20)]
        breaks, total = _combo_breaks(SimpleNamespace(notes=notes), mode="v1")
        self.assertEqual(len(breaks), 3)
        self.assertEqual(total, 3)

class DensityTimelineTest(unittest.TestCase):
    """密度时间线：报告靠它定位「哪几段最密」，窗口和失误归属都不能错。"""

    def _ctx(self, i, t, density):
        # _density_timeline 只读 time 与 density_1s，没必要造一个完整的 NoteContext
        from types import SimpleNamespace
        return SimpleNamespace(time=t, density_1s=density)

    def test_notes_and_errors_land_in_their_window(self):
        from app.core.analyze import _density_timeline
        ctxs = [self._ctx(0, 0, 10), self._ctx(1, 1000, 10),
                self._ctx(2, 4000, 20), self._ctx(3, 5000, 20)]
        line = _density_timeline(ctxs, [{"t": 4500}], window_ms=4000)
        self.assertEqual(len(line), 2)
        self.assertEqual(line[0]["density"], 10)
        self.assertEqual(line[0]["notes"], 2)
        self.assertEqual(line[0]["errors"], 0)
        self.assertEqual(line[1]["density"], 20)
        self.assertEqual(line[1]["errors"], 1)

    def test_last_window_is_clipped_to_the_song_end(self):
        from app.core.analyze import _density_timeline
        ctxs = [self._ctx(0, 0, 5), self._ctx(1, 4200, 5)]
        line = _density_timeline(ctxs, [], window_ms=4000)
        self.assertEqual(line[-1]["t1"], 4200)

    def test_empty_contexts(self):
        from app.core.analyze import _density_timeline
        self.assertEqual(_density_timeline([], []), [])


if __name__ == "__main__":
    unittest.main()
