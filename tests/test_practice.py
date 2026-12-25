"""练习谱面裁切：八拍对齐、时间轴缩放、长条截断与元数据改写。"""

import unittest

from app.core import practice

OSU = """osu file format v14

[General]
AudioFilename: audio.mp3
AudioLeadIn: 0
PreviewTime: 12345
Mode: 3

[Metadata]
Title:Test Song
TitleUnicode:Test Song
Artist:Test Artist
Creator:Mapper
Version:Insane
BeatmapID:123
BeatmapSetID:456

[Difficulty]
CircleSize:4
OverallDifficulty:8

[Events]
//Background and Video events
0,0,"bg.jpg",0,0
Video,0,"pv.mp4"
Sprite,Foreground,Centre,"sb.png",320,240

[TimingPoints]
1000,333.333333333333,4,2,0,60,1,0
1000,-100,4,2,0,60,0,0
5000,-50,4,2,0,60,0,0

[HitObjects]
64,192,1000,1,0,0:0:0:0:
192,192,1166,1,0,0:0:0:0:
320,192,1333,128,0,3000:0:0:0:0:
448,192,5000,1,0,0:0:0:0:
64,192,5166,1,0,0:0:0:0:
192,192,5333,1,0,0:0:0:0:
320,192,8000,128,0,9500:0:0:0:0:
448,192,12000,1,0,0:0:0:0:
"""

R = 0.9


def _objects(text: str) -> list[list[str]]:
    body = text.split("[HitObjects]")[1]
    return [ln.split(",") for ln in body.splitlines() if ln.strip() and ln[0].isdigit()]


class CutTest(unittest.TestCase):
    def setUp(self):
        self.out = practice.cut(OSU, 5000, 8000)
        self.text = self.out["text"]

    def test_aligned_to_eight_beats(self):
        # 180 BPM → 一拍 333.333ms，八拍 2666.667ms；base 在 1000
        self.assertAlmostEqual(self.out["cutStart"], 3666.667, places=2)
        self.assertAlmostEqual(self.out["cutEnd"], 9000.0, places=2)
        span = self.out["cutEnd"] - self.out["cutStart"]
        self.assertAlmostEqual(span / (333.333333333333 * 8),
                               round(span / (333.333333333333 * 8)), places=6)

    def test_times_scaled_and_padded(self):
        rows = _objects(self.text)
        first = min(rows, key=lambda r: int(r[2]))
        expect = round((5000 - self.out["cutStart"]) / R + 3000)
        self.assertEqual(int(first[2]), expect)

    def test_red_line_beat_length_scaled(self):
        tps = self.text.split("[TimingPoints]")[1].split("[HitObjects]")[0]
        red = [ln for ln in tps.splitlines() if ln.strip() and ln.split(",")[6] == "1"]
        self.assertTrue(red)
        beat = float(red[0].split(",")[1])
        self.assertAlmostEqual(beat, 333.333333333333 / R, places=6)

    def test_green_line_beat_length_kept(self):
        tps = self.text.split("[TimingPoints]")[1].split("[HitObjects]")[0]
        green = [ln for ln in tps.splitlines() if ln.strip() and ln.split(",")[6] == "0"]
        self.assertTrue(green)
        # 段首那条要复制到 3000ms，SV 值（负的 beatLength）不能被缩放
        self.assertIn("-100", [ln.split(",")[1] for ln in green])

    def test_head_timing_point_moved_to_pad(self):
        tps = self.text.split("[TimingPoints]")[1].split("[HitObjects]")[0]
        first = [ln for ln in tps.splitlines() if ln.strip()][0]
        self.assertEqual(int(first.split(",")[0]), 3000)

    def test_objects_outside_removed(self):
        rows = _objects(self.text)
        times = [int(r[2]) for r in rows]
        self.assertTrue(all(t >= 3000 for t in times))
        upper = 3000 + (self.out["cutEnd"] - self.out["cutStart"]) / R + 1
        self.assertTrue(all(t <= upper for t in times))

    def test_title_untouched(self):
        # 曲名一个字都不能改：改了就会被 osu 当成另一张图，没法并进原图包
        self.assertIn("Title:Test Song\n", self.text)
        self.assertIn("TitleUnicode:Test Song\n", self.text)
        self.assertNotIn("练习", self.text)

    def test_version_and_audio_rewritten(self):
        self.assertIn("Version:Slice0.9\n", self.text)
        self.assertIn("AudioFilename: slice-0.9.wav", self.text)
        self.assertIn("PreviewTime: -1", self.text)
        self.assertNotIn("BeatmapID:", self.text)
        self.assertNotIn("BeatmapSetID:", self.text)

    def test_background_kept_video_dropped(self):
        self.assertIn('0,0,"bg.jpg"', self.text)
        self.assertNotIn("Video,", self.text)
        self.assertNotIn("Sprite,", self.text)

    def test_file_name_uses_slice_label(self):
        self.assertEqual(self.out["fileName"], "Test Artist - Test Song [Slice0.9].osz")
        self.assertEqual(self.out["audioName"], "slice-0.9.wav")

    def test_meta_numbers(self):
        self.assertAlmostEqual(self.out["rate"], R, places=9)
        self.assertEqual(self.out["rateText"], "0.90")
        self.assertEqual(self.out["label"], "Slice0.9")
        self.assertEqual(self.out["padMs"], 3000)
        self.assertAlmostEqual(self.out["sourceBpm"], 180.0, places=2)
        self.assertAlmostEqual(self.out["bpm"], 162.0, places=2)
        self.assertGreater(self.out["objects"], 0)

    def test_tail_included_in_audio(self):
        self.assertEqual(self.out["audioEnd"], self.out["cutEnd"] + self.out["tailMs"])


class RateTest(unittest.TestCase):
    def test_rate_label(self):
        self.assertEqual(practice.rate_label(0.9), "Slice0.9")
        self.assertEqual(practice.rate_label(0.85), "Slice0.85")
        self.assertEqual(practice.rate_label(1.0), "Slice1")
        # 加速版单独一个前缀：选歌界面里一眼能分出「慢练切片」和「提速版」
        self.assertEqual(practice.rate_label(1.1), "Rate1.1")
        self.assertEqual(practice.rate_label(1.05), "Rate1.05")

    def test_custom_rate(self):
        out = practice.cut(OSU, 5000, 8000, rate=0.8)
        self.assertIn("Version:Slice0.8\n", out["text"])
        self.assertIn("AudioFilename: slice-0.8.wav", out["text"])
        self.assertTrue(out["fileName"].endswith("[Slice0.8].osz"))

    def test_rejects_out_of_range(self):
        for bad in (0.0, 0.05, 2.5):
            with self.assertRaises(ValueError):
                practice.cut(OSU, 5000, 8000, rate=bad)


class HoldTest(unittest.TestCase):
    def test_hold_cut_at_start(self):
        # 起点落在长条中间：起手截到 cutStart，长度仍在
        out = practice.cut(OSU, 2000, 5000)
        rows = _objects(out["text"])
        holds = [r for r in rows if int(r[3]) & 128]
        self.assertTrue(holds)
        for r in holds:
            end = int(r[5].split(":")[0])
            self.assertGreater(end, int(r[2]))

    def test_no_tiny_holds_left(self):
        # 不变量：截断后不能留下只有几毫秒的长条，否则下限时闪一下
        out = practice.cut(OSU, 2000, 8000)
        for row in _objects(out["text"]):
            if int(row[3]) & 128:
                end = int(row[5].split(":")[0])
                self.assertGreaterEqual(end - int(row[2]), practice.MIN_HOLD_MS)

    def test_far_t1_clamped_to_song_end(self):
        # t1 传 1e8 时不能把 cutEnd 拉到音频取不到的地方
        out = practice.cut(OSU, 1000, 10_000_000)
        step = 333.333333333333 * 8
        self.assertLessEqual(out["cutEnd"], 12000 + step * 2 + 1)
        self.assertEqual(out["objects"], len(_objects(OSU)))   # 全部落在段内

    def test_reversed_range(self):
        a = practice.cut(OSU, 8000, 5000)
        b = practice.cut(OSU, 5000, 8000)
        self.assertEqual(a["cutStart"], b["cutStart"])
        self.assertEqual(a["cutEnd"], b["cutEnd"])

    def test_too_short_raises(self):
        with self.assertRaises(ValueError):
            practice.cut(OSU, 5000, 5000)

    def test_no_timing_points_raises(self):
        with self.assertRaises(ValueError):
            practice.cut(OSU.split("[TimingPoints]")[0] + "[HitObjects]\n", 1000, 2000)


class FullMapTest(unittest.TestCase):
    """提速练习不裁段：整张图重新打包，物件一个不少。"""

    def setUp(self):
        self.out = practice.cut(OSU, 0, 0, rate=1.1, full=True)
        self.text = self.out["text"]

    def test_keeps_every_object(self):
        self.assertEqual(len(_objects(self.text)), len(_objects(OSU)))
        self.assertEqual(self.out["cutStart"], 0.0)
        self.assertEqual(self.out["cutEnd"], 12000.0)

    def test_times_scaled_from_zero(self):
        first = min(_objects(self.text), key=lambda r: int(r[2]))
        self.assertEqual(int(first[2]), round(1000 / 1.1 + 3000))

    def test_label_and_audio_follow_rate(self):
        self.assertEqual(self.out["label"], "Rate1.1")
        self.assertIn("Version:Rate1.1", self.text)
        self.assertIn("AudioFilename: rate-1.1.wav", self.text)
        self.assertTrue(self.out["fileName"].endswith("[Rate1.1].osz"))
        self.assertAlmostEqual(self.out["bpm"], 198.0, places=1)

    def test_title_still_untouched(self):
        self.assertIn("Title:Test Song\n", self.text)

    def test_rate_upper_bound(self):
        ok = practice.cut(OSU, 0, 0, rate=1.5, full=True)
        self.assertIn("Version:Rate1.5", ok["text"])
        with self.assertRaises(ValueError):
            practice.cut(OSU, 0, 0, rate=2.5, full=True)


if __name__ == "__main__":
    unittest.main()
