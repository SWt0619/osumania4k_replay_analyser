"""谱面解析与判定窗口的边界行为。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.beatmap import (  # noqa: E402
    judge_offset,
    judgement_windows,
    parse_osu_file,
    parse_osu_text,
    resolve_audio,
)
from tests.helpers import osu_text, write


class JudgementWindowTest(unittest.TestCase):
    def test_windows_follow_official_formula(self):
        w = judgement_windows(0)
        self.assertEqual(w["perfect"], 16.0)
        self.assertEqual(w["great"], 64.0)
        self.assertEqual(w["good"], 97.0)
        self.assertEqual(w["ok"], 127.0)
        self.assertEqual(w["meh"], 151.0)
        self.assertEqual(w["miss"], 188.0)

    def test_windows_floor_with_od(self):
        # OD 8.5：GREAT = 64 - 25.5 = 38.5，官方口径向下取整
        w = judgement_windows(8.5)
        self.assertEqual(w["great"], 38.0)
        self.assertEqual(w["meh"], 125.0)

    def test_od_out_of_range_is_clamped(self):
        self.assertEqual(judgement_windows(-5), judgement_windows(0))
        self.assertEqual(judgement_windows(99), judgement_windows(10))

    def test_perfect_window_is_fixed(self):
        self.assertEqual(judgement_windows(0)["perfect"], judgement_windows(10)["perfect"])

    def test_score_v2_perfect_has_no_float_drift(self):
        # ScoreV2 的 320 窗口 = 24.9 - 1.1×OD。OD 9 时直接 floor(24.9 - 9.9) 会得到
        # 14.999999999999998 → 14ms，边界上一批音掉成 300，准确率整体偏低。
        self.assertEqual(judgement_windows(9.0, True)["perfect"], 15.0)
        self.assertEqual(judgement_windows(5.0, True)["perfect"], 19.0)
        self.assertEqual(judgement_windows(10.0, True)["perfect"], 13.0)

    def test_all_windows_match_exact_arithmetic(self):
        """每个 0.1 OD 的六档窗口都要和十进制精确值一致，不能在任何一档掉 1ms。"""
        from decimal import Decimal as D

        for od10 in range(0, 101):
            od = od10 / 10.0
            v1 = judgement_windows(od)
            v2 = judgement_windows(od, True)
            for key, base in (("great", 64), ("good", 97), ("ok", 127),
                              ("meh", 151), ("miss", 188)):
                want = float(int(D(base) - D(3) * D(od10) / D(10)))
                self.assertEqual(v1[key], want, (od, key))
                self.assertEqual(v2[key], want, (od, key))
            raw = (D("22.4") - D("0.6") * D(od10) / D(10) if od10 <= 50
                   else D("24.9") - D("1.1") * D(od10) / D(10))
            self.assertEqual(v2["perfect"], float(int(raw)), (od, "perfect"))

    def test_judge_offset_boundaries(self):
        # OD 8 → great 40。误差按四舍五入后再比窗口
        self.assertEqual(judge_offset(16.0, 8), "perfect")
        self.assertEqual(judge_offset(16.4, 8), "perfect")
        self.assertEqual(judge_offset(16.6, 8), "great")
        self.assertEqual(judge_offset(40.0, 8), "great")
        self.assertEqual(judge_offset(-40.0, 8), "great")
        self.assertEqual(judge_offset(40.6, 8), "good")
        self.assertEqual(judge_offset(127.4, 8), "meh")
        self.assertEqual(judge_offset(127.6, 8), "miss")


class OsuParseTest(unittest.TestCase):
    def test_columns_and_holds(self):
        text = osu_text([(1000, 0, None), (1500, 3, 2000)], keys=4)
        bm = parse_osu_text(text)
        self.assertEqual(bm.keys, 4)
        self.assertEqual([o.column for o in bm.objects], [0, 3])
        self.assertFalse(bm.objects[0].is_hold)
        self.assertTrue(bm.objects[1].is_hold)
        self.assertEqual(bm.objects[1].end_time, 2000.0)

    def test_out_of_range_x_is_clamped(self):
        text = osu_text([(1000, 0, None)], keys=4).replace("64,192,1000", "9999,192,1000")
        bm = parse_osu_text(text)
        self.assertEqual(bm.objects[0].column, 3)

    def test_malformed_lines_are_skipped(self):
        text = osu_text([(1000, 0, None)]) + "not,a,valid,line\n\n"
        bm = parse_osu_text(text)
        self.assertEqual(len(bm.objects), 1)

    def test_unknown_sections_are_ignored(self):
        text = osu_text([(1000, 0, None)]) + "\n[SomeNewSection]\nkey:value\n"
        bm = parse_osu_text(text)
        self.assertEqual(len(bm.objects), 1)

    def test_bom_and_crlf(self):
        path = write(b"\xef\xbb\xbf" + osu_text([(1000, 1, None)]).replace("\n", "\r\n").encode("utf-8"), ".osu")
        bm = parse_osu_file(path)
        self.assertEqual(bm.objects[0].column, 1)
        self.assertTrue(bm.md5)

    def test_empty_hitobjects(self):
        text = osu_text([])
        bm = parse_osu_text(text)
        self.assertEqual(bm.objects, [])
        self.assertEqual(bm.first_time, 0.0)
        self.assertEqual(bm.duration, 0.0)
        self.assertEqual(bm.column_counts(), [0, 0, 0, 0])

    def test_objects_are_sorted_and_indexed(self):
        text = osu_text([(2000, 2, None), (1000, 0, None)])
        bm = parse_osu_text(text)
        self.assertEqual([o.time for o in bm.objects], [1000.0, 2000.0])
        self.assertEqual([o.index for o in bm.objects], [0, 1])

    def test_title_falls_back_to_placeholder(self):
        text = osu_text([(1000, 0, None)]).replace("Title:Test Song\n", "").replace(
            "TitleUnicode:Test Song\n", "")
        bm = parse_osu_text(text)
        self.assertEqual(bm.title, "(未知曲目)")


class AudioResolveTest(unittest.TestCase):
    def test_finds_declared_file(self):
        d = os.path.dirname(write(b"x", ".osu"))
        open(os.path.join(d, "audio.mp3"), "wb").close()
        self.assertTrue(resolve_audio(d, "audio.mp3").endswith("audio.mp3"))

    def test_falls_back_to_same_stem_other_extension(self):
        d = os.path.dirname(write(b"x", ".osu"))
        open(os.path.join(d, "audio.ogg"), "wb").close()
        self.assertTrue(resolve_audio(d, "audio.mp3").endswith("audio.ogg"))

    def test_falls_back_to_only_audio_in_dir(self):
        d = os.path.dirname(write(b"x", ".osu"))
        open(os.path.join(d, "song.ogg"), "wb").close()
        open(os.path.join(d, "hitsound.wav"), "wb").close()
        self.assertTrue(resolve_audio(d, "missing.mp3").endswith("song.ogg"))

    def test_missing_dir_returns_empty(self):
        self.assertEqual(resolve_audio("Z:/definitely/not/here", "a.mp3"), "")


if __name__ == "__main__":
    unittest.main()
