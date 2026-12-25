"""边界场景：极小/极大谱面、残缺回放、键数不符、空媒体、时间轴上限。

这些用例的目的不是覆盖率，而是把「真实库里会遇到的怪文件」逐个钉住行为：
跑不崩、给得出话、且不会悄悄把结果算成另一回事。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import http.client

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.analyze import AnalyzeError, analyze, set_msd_cache_path, _pick_bucket_ms, _peak_nps  # noqa: E402
from app.core.beatmap import parse_osu_text  # noqa: E402
from app.core.osr import parse_osr  # noqa: E402
from tests.helpers import osr_bytes, osu_text, write  # noqa: E402


def analyze_case(objects, frames, **kw):
    bm_path = write(osu_text(objects, **kw), ".osu")
    rep_path = write(osr_bytes(frames), ".osr")
    set_msd_cache_path("")
    return analyze(rep_path, beatmap_path=bm_path)


class TinyMapTest(unittest.TestCase):
    def test_single_note_map(self):
        data = analyze_case([(1000, 0, None)], [(1000, 1)])
        self.assertEqual(data["beatmap"]["notes"], 1)
        self.assertEqual(len(data["notes"]), 1)
        self.assertEqual(len(data["blocks"]), 1)
        self.assertEqual(data["summary"]["accuracy"], 100.0)
        self.assertEqual(data["projection"]["fixable"], 0)
        self.assertTrue(data["evaluation"]["headline"])

    def test_two_note_map_with_one_miss(self):
        data = analyze_case([(1000, 0, None), (1200, 1, None)], [(1000, 1)])
        self.assertEqual(data["summary"]["counts"]["miss"], 1)
        self.assertAlmostEqual(data["summary"]["accuracy"], 50.0)

    def test_only_4k_is_accepted(self):
        # 入口锁死：4 键以外的谱面一律拒绝，错误信息里要带实际键数与曲名
        for keys in (1, 5, 7, 10, 18):
            objects = [(1000 + i * 110, i % keys, None) for i in range(40)]
            frames = [(t, 1 << c) for t, c, _ in objects]
            with self.subTest(keys=keys):
                with self.assertRaises(AnalyzeError) as ctx:
                    analyze_case(objects, frames, keys=keys)
                msg = str(ctx.exception)
                self.assertIn("4K", msg)
                self.assertIn("%dK" % keys, msg)

    def test_4k_is_accepted(self):
        objects = [(1000 + i * 110, i % 4, None) for i in range(40)]
        data = analyze_case(objects, [(t, 1 << c) for t, c, _ in objects], keys=4)
        self.assertEqual(data["beatmap"]["keys"], 4)
        self.assertEqual(len(data["columnStats"]), 4)


class TimeAxisEdgeTest(unittest.TestCase):
    def test_notes_starting_at_zero(self):
        objects = [(0, 0, None), (125, 1, None), (250, 2, None)]
        data = analyze_case(objects, [(0, 1), (125, 2), (250, 4)])
        self.assertEqual(data["beatmap"]["firstObject"], 0)
        self.assertEqual(data["timeline"]["buckets"][0]["t"], 0)
        self.assertGreaterEqual(data["timeline"]["buckets"][0]["notes"], 1)

    def test_negative_first_note(self):
        # 前奏在 0 之前（offset 为负的谱面）：t0 取 0，负时间落进第 0 桶
        objects = [(-500, 0, None), (0, 1, None), (500, 2, None)]
        data = analyze_case(objects, [(-500, 1), (0, 2), (500, 4)])
        self.assertEqual(data["beatmap"]["firstObject"], -500)
        self.assertLessEqual(data["timeline"]["buckets"][0]["t"], 0)

    def test_very_long_map_is_bucket_capped(self):
        # 两小时、100 个音：自适应段长会撞上限，段数必须被压回 2000 以内
        objects = [(i * 72000, i % 4, None) for i in range(100)]
        data = analyze_case(objects, [(t, 1 << c) for t, c, _ in objects])
        self.assertLessEqual(len(data["timeline"]["buckets"]), 2001)
        self.assertGreaterEqual(data["timeline"]["bucket"], 2000)

    def test_bucket_picker_on_empty_and_single(self):
        self.assertEqual(_pick_bucket_ms([]), 2000.0)
        single = parse_osu_text(osu_text([(1000, 0, None)])).objects
        self.assertGreaterEqual(_pick_bucket_ms(single), 250.0)

    def test_peak_nps_window(self):
        from app.core.match import JudgedNote

        notes = [JudgedNote(index=i, obj_index=i, column=0, note_time=1000 + i * 50.0,
                            is_hold=False, end_time=None, judgement="perfect", delta=0.0,
                            press_time=0.0) for i in range(40)]
        self.assertGreater(_peak_nps(notes), 1.0)
        self.assertEqual(_peak_nps([]), 0.0)

    def test_no_timing_points_falls_back(self):
        text = osu_text([(1000 + i * 120, i % 4, None) for i in range(80)])
        text = text.replace("0,500,4,2,1,60,1,0\n1000,-100,4,2,1,60,0,0\n", "")
        bm_path = write(text, ".osu")
        rep_path = write(osr_bytes([(1000 + i * 120, 1 << (i % 4)) for i in range(80)]), ".osr")
        set_msd_cache_path("")
        data = analyze(rep_path, beatmap_path=bm_path)
        self.assertTrue(data["ok"])
        self.assertEqual(data["beatmap"]["bpm"], 0.0)


class BrokenReplayTest(unittest.TestCase):
    def test_replay_without_presses(self):
        # 只有「松手/空状态」帧：所有物件记为漏接，并明确提示
        data = analyze_case([(1000, 0, None), (1200, 1, None)], [(1000, 0)])
        self.assertEqual(data["summary"]["counts"]["miss"], 2)
        self.assertTrue(any("没有任何按键事件" in w for w in data["warnings"]))

    def test_truncated_replay_sets_single_warning(self):
        objects = [(1000 + i * 100, i % 4, None) for i in range(80)]
        bm_path = write(osu_text(objects), ".osu")
        frames = [(t, 1 << c) for t, c, _ in objects]
        rep_path = write(osr_bytes(frames, truncated=True), ".osr")
        set_msd_cache_path("")
        data = analyze(rep_path, beatmap_path=bm_path)
        self.assertIn("warning", data)
        self.assertIn("不完整", data["warning"])

    def test_beatmap_md5_mismatch_is_reported(self):
        objects = [(1000, 0, None)]
        bm_path = write(osu_text(objects), ".osu")
        rep_path = write(osr_bytes([(1000, 1)], beatmap_md5="0" * 32), ".osr")
        set_msd_cache_path("")
        data = analyze(rep_path, beatmap_path=bm_path)
        self.assertTrue(any("MD5" in w for w in data["warnings"]))

    def test_more_columns_than_beatmap(self):
        objects = [(1000 + i * 120, i % 4, None) for i in range(24)]
        bm_path = write(osu_text(objects, keys=4), ".osu")
        frames = [(t, 1 << (5 if i % 2 else c)) for i, (t, c, _) in enumerate(objects)]
        rep_path = write(osr_bytes(frames), ".osr")
        set_msd_cache_path("")
        data = analyze(rep_path, beatmap_path=bm_path)
        self.assertTrue(any("第 6 列" in w for w in data["warnings"]))
        self.assertGreater(data["summary"]["ghosts"], 0)

    def test_hold_shorter_than_note_is_not_hold(self):
        bm = parse_osu_text(osu_text([(1000, 0, 999)]))
        self.assertFalse(bm.objects[0].is_hold)

    def test_zero_length_hold_keeps_its_explicit_type(self):
        bm = parse_osu_text(osu_text([(1000, 0, 1000)]))
        self.assertTrue(bm.objects[0].is_hold)

    def test_duplicate_simultaneous_notes(self):
        objects = [(1000, 0, None), (1000, 1, None), (1200, 2, None)]
        data = analyze_case(objects, [(1000, 0b11), (1200, 0b100)])
        self.assertEqual(data["summary"]["counts"]["perfect"], 3)


class EmptyInputTest(unittest.TestCase):
    def test_zero_frame_replay_is_rejected(self):
        bm_path = write(osu_text([(1000, 0, None)]), ".osu")
        # 声明了压缩块但内容为空帧：解出来只有种子帧
        rep_path = write(osr_bytes([]), ".osr")
        with self.assertRaises(Exception):
            analyze(rep_path, beatmap_path=bm_path)

    def test_empty_osr_file(self):
        from app.core.osr import OsrError

        with self.assertRaises(OsrError):
            parse_osr(write(b"", ".osr"))

    def test_analysis_requires_beatmap_when_library_empty(self):
        import unittest.mock as mock

        from app.core import analyze as analyze_mod
        from app.core.library import Library

        rep_path = write(osr_bytes([(1000, 1)]), ".osr")
        with mock.patch.object(analyze_mod, "get_library", lambda root=None, force=False: Library()):
            with self.assertRaises(AnalyzeError) as ctx:
                analyze(rep_path)
        self.assertIn("曲库", str(ctx.exception))


class BeatmapRescanTest(unittest.TestCase):
    """曲库里找不到谱面时要自动重扫一次 —— lazer 新下载的图不在 Songs 下。"""

    def test_missing_beatmap_triggers_one_rescan(self):
        import unittest.mock as mock

        from app.core import analyze as analyze_mod

        osu_path = write(osu_text([(1000, 0, None)], title="Fresh", version="diff"), ".osu")
        entry = mock.Mock(path=osu_path)
        calls = []

        def fake_lib(root=None, force=False):
            calls.append(force)
            lib = mock.Mock()
            lib.entries = [object()]
            # 第一次（旧索引）找不到，重扫之后才找到
            lib.find = mock.Mock(return_value=None if len(calls) == 1 else entry)
            return lib

        analyze_mod._last_force_scan[0] = 0.0
        with mock.patch.object(analyze_mod, "get_library", fake_lib):
            beatmap, source = analyze_mod._find_beatmap(
                mock.Mock(beatmap_md5=analyze_mod.parse_osu_file(osu_path).md5), None, None)

        self.assertEqual(source, "auto")
        self.assertEqual(calls, [False, True], "没在找不到时重扫")
        self.assertEqual(beatmap.keys, 4)

    def test_rescan_is_throttled(self):
        """连着几次找不到同一张图，不该每次都重扫（每次一两秒）。"""
        import unittest.mock as mock

        from app.core import analyze as analyze_mod

        calls = []

        def fake_lib(root=None, force=False):
            calls.append(force)
            lib = mock.Mock()
            lib.entries = [object()]
            lib.find = mock.Mock(return_value=None)
            return lib

        analyze_mod._last_force_scan[0] = 0.0
        with mock.patch.object(analyze_mod, "get_library", fake_lib):
            for _ in range(3):
                with self.assertRaises(AnalyzeError):
                    analyze_mod._find_beatmap(mock.Mock(beatmap_md5="deadbeef"), None, None)

        self.assertEqual(calls.count(True), 1, "重扫没有被节流")
        analyze_mod._last_force_scan[0] = 0.0


class MediaEdgeTest(unittest.TestCase):
    """空文件、超界 Range、过期会话。"""

    @classmethod
    def setUpClass(cls):
        from app import server

        cls.server = server
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, dict(r.getheaders()), body

    def test_zero_byte_audio(self):
        d = tempfile.mkdtemp(prefix="score_zero_")
        path = os.path.join(d, "empty.mp3")
        open(path, "wb").close()
        sid = self.server.SESSIONS.create({}, path, "")
        status, headers, body = self.call("/api/media/%s/audio" % sid)
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Content-Length"], "0")
        self.assertEqual(body, b"")

    def test_range_past_end(self):
        d = tempfile.mkdtemp(prefix="score_media_")
        path = os.path.join(d, "a.mp3")
        with open(path, "wb") as f:
            f.write(b"0123456789")
        sid = self.server.SESSIONS.create({}, path, "")
        status, headers, body = self.call("/api/media/%s/audio" % sid, {"Range": "bytes=8-99"})
        self.assertEqual(status, 206)
        # 结尾要被夹到文件末尾，否则响应头与实际字节数对不上
        self.assertEqual(dict(headers)["Content-Range"], "bytes 8-9/10")
        self.assertEqual(dict(headers)["Content-Length"], "2")
        self.assertEqual(body, b"89")
        status, _, _ = self.call("/api/media/%s/audio" % sid, {"Range": "bytes=-99"})
        self.assertEqual(status, 206)

    def test_note_index_out_of_range(self):
        sid = self.server.SESSIONS.create({}, "", "", {"columns": ["x.png"], "lnBody": "", "lnTail": ""})
        status, _, _ = self.call("/api/media/%s/note5" % sid)
        self.assertEqual(status, 404)

    def test_expired_session(self):
        status, _, body = self.call("/api/media/deadbeef/audio")
        self.assertEqual(status, 404)
        self.assertIn("会话已过期", json.loads(body)["error"])


if __name__ == "__main__":
    unittest.main()
