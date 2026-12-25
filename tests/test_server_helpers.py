"""重构时抽出来的两个纯函数：Range 解析与 base64 上传落盘。

它们原先躺在 `_send_range` / 两个选谱面接口里，只能通过 HTTP 间接验证；
抽成纯函数后，边界条件（后缀 Range、空文件、垃圾 base64）可以直接断言，
出问题时能一眼看出是哪一支算错了。
"""

from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import server  # noqa: E402


class RangeBoundsTest(unittest.TestCase):
    def test_no_header_means_whole_file(self):
        self.assertEqual(server._range_bounds(None, 10), (0, 9, False))
        self.assertEqual(server._range_bounds("", 10), (0, 9, False))

    def test_malformed_header_falls_back_to_whole_file(self):
        # 认不出来的 Range 不能变成 416：浏览器/下载器会带各种前缀
        self.assertEqual(server._range_bounds("items=0-3", 10), (0, 9, False))

    def test_explicit_range(self):
        self.assertEqual(server._range_bounds("bytes=0-3", 10), (0, 3, True))
        self.assertEqual(server._range_bounds("bytes=7-", 10), (7, 9, True))

    def test_suffix_range(self):
        # bytes=-4 = 最后 4 个字节（早先按 0..4 处理过，是需要回归的一条）
        self.assertEqual(server._range_bounds("bytes=-4", 10), (6, 9, True))
        # 后缀比文件还长时从 0 开始，不能算出负下标
        self.assertEqual(server._range_bounds("bytes=-99", 10), (0, 9, True))

    def test_zero_suffix_is_unsatisfiable(self):
        # bytes=-0 是空区间：要 416，不能算出 Content-Range: bytes 10-9/10 这种倒挂的 206
        self.assertIsNone(server._range_bounds("bytes=-0", 10))
        self.assertIsNone(server._range_bounds("bytes=-00", 10))

    def test_end_is_clamped(self):
        self.assertEqual(server._range_bounds("bytes=5-99", 10), (5, 9, True))

    def test_unsatisfiable(self):
        self.assertIsNone(server._range_bounds("bytes=99-200", 10))
        self.assertIsNone(server._range_bounds("bytes=5-1", 10))
        # 空文件上的任何 Range 都不可满足
        self.assertIsNone(server._range_bounds("bytes=0-0", 0))

    def test_empty_file_without_range(self):
        self.assertEqual(server._range_bounds(None, 0), (0, -1, False))


class SaveBase64UploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_upload_")
        self.patch = mock.patch.object(server, "CACHE_DIR", self.tmp)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_field(self):
        path, problem = server._save_base64_upload({}, "beatmap", ".osu")
        self.assertEqual(path, "")
        self.assertEqual(problem, "没有收到谱面文件")

    def test_invalid_base64(self):
        # 旧实现要的是"别把垃圾静默解成空字节"，否则会返回一份假元数据
        path, problem = server._save_base64_upload({"beatmap": "!!!"}, "beatmap", ".osu")
        self.assertEqual(path, "")
        self.assertEqual(problem, "谱面文件的 base64 解码失败")

    def test_empty_payload(self):
        # 空内容的 base64 就是空串，会先被"没有收到"挡住；
        # 函数里那句"谱面文件是空的"只是防御性兜底，正常情况下走不到
        empty = base64.b64encode(b"").decode("ascii")
        path, problem = server._save_base64_upload({"beatmap": empty}, "beatmap", ".osu")
        self.assertEqual(path, "")
        self.assertEqual(problem, "没有收到谱面文件")

    def test_writes_file_with_suffix(self):
        raw = b"osu file format v14\n"
        data = base64.b64encode(raw).decode("ascii")
        path, problem = server._save_base64_upload({"osu": data}, "osu", ".osu")
        self.assertEqual(problem, "")
        self.assertTrue(path.lower().endswith(".osu"))
        self.assertTrue(path.startswith(os.path.join(self.tmp, "uploads")))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), raw)



class DanChangeTest(unittest.TestCase):
    """导入一局之后综合段位动了多少（总览页那张涨跌卡）。

    折合本身在 progress 里，这里只锁「前后两次比较」这一层：
    把这一局的 dan_value 换回旧值就是导入前，别把同一个数拿来跟自己比。
    """

    def _run(self, sessions, key, old, visible=True):
        def fake_eval(rows, profile=None):
            vals = [float(r["dan_value"]) for r in rows
                    if r.get("dan_value") is not None and r.get("entered")]
            dan = round(sum(vals) / len(vals), 2) if vals else None
            return {"overall": {"visible": visible and dan is not None,
                                "dan": dan, "count": len(vals)}}

        with mock.patch.object(server.history, "all_sessions", return_value=sessions), \
             mock.patch.object(server.progress, "evaluate", side_effect=fake_eval), \
             mock.patch.object(server, "_profile_from_config", return_value={}):
            return server._dan_change(key, old)

    def test_rise_is_positive(self):
        sessions = [{"key": "a", "dan_value": 12.0, "entered": True},
                    {"key": "b", "dan_value": 11.0, "entered": True}]
        out = self._run(sessions, "a", 10.0)
        self.assertEqual(out["delta"], 1.0)
        self.assertEqual((out["from"], out["to"]), (10.5, 11.5))
        self.assertIn("段", out["toLabel"])

    def test_drop_is_negative(self):
        # 这一局把估算值从 12 拉到 11.5：卡片要显示成下降
        sessions = [{"key": "a", "dan_value": 11.0, "entered": True},
                    {"key": "b", "dan_value": 12.0, "entered": True}]
        out = self._run(sessions, "a", 13.0)
        self.assertEqual(out["delta"], -1.0)

    def test_first_play_counts_from_nothing(self):
        # 这一局之前没有段位（None）等于不计入，不是跟自己比
        sessions = [{"key": "a", "dan_value": 12.0, "entered": True},
                    {"key": "b", "dan_value": 11.0, "entered": True}]
        out = self._run(sessions, "a", None)
        self.assertEqual((out["from"], out["to"]), (11.0, 11.5))
        self.assertEqual(out["delta"], 0.5)

    def test_unchanged_returns_none(self):
        sessions = [{"key": "a", "dan_value": 12.0, "entered": True}]
        self.assertIsNone(self._run(sessions, "a", 12.0))

    def test_invisible_sample_returns_none(self):
        sessions = [{"key": "a", "dan_value": 12.0, "entered": True}]
        self.assertIsNone(self._run(sessions, "a", 10.0, visible=False))


class CutParamsTest(unittest.TestCase):
    """裁切请求的解析：时间、倍率、全曲开关。

    这三件事原先挤在 practice_cut 里，只能通过 HTTP 间接验证。
    """

    def test_reads_all_fields(self):
        t0, t1, rate, full = server._cut_params(
            {"t0": "1000", "t1": 2500.5, "rate": "1.1", "full": True})
        self.assertEqual((t0, t1, rate, full), (1000.0, 2500.5, 1.1, True))

    def test_rate_defaults_to_slow_practice(self):
        # 前端不带 rate 时按 0.9 慢练处理
        self.assertEqual(server._cut_params({"t0": 0, "t1": 5000})[2], 0.9)
        self.assertEqual(server._cut_params({"t0": 0, "t1": 5000, "rate": "x"})[2], 0.9)

    def test_missing_times_raise(self):
        for req in ({}, {"t0": 1}, {"t0": 1, "t1": "abc"}):
            with self.assertRaises(ValueError):
                server._cut_params(req)

    def test_rate_out_of_range_raises(self):
        for rate in (0.4, 2.01, -1):
            with self.assertRaises(ValueError):
                server._cut_params({"t0": 0, "t1": 5000, "rate": rate})

    def test_zero_rate_falls_back_to_default(self):
        # 0 在 JSON 里等于"没填"，沿用 0.9 而不是报错：老前端不带这个字段
        self.assertEqual(server._cut_params({"t0": 0, "t1": 5000, "rate": 0})[2], 0.9)


class CutStoreTest(unittest.TestCase):
    """裁切票据表：多线程写入时不能一边插一边遍历。

    真实场景是用户连点两次「练这一段」，两个 POST 线程同时进来。
    断言的是可观察契约：条数不超上限、过期项会被清掉、并发写不抛异常。
    """

    def setUp(self):
        self._saved = dict(server._CUTS)
        server._CUTS.clear()

    def tearDown(self):
        server._CUTS.clear()
        server._CUTS.update(self._saved)

    def test_prunes_expired_and_caps_size(self):
        server._put_cut("old", {"text": "", "audio": "", "meta": {},
                                "bg": ("", ""), "at": 0.0})
        self.assertNotIn("old", server._CUTS)
        for i in range(server._CUT_MAX + 5):
            server._put_cut("c%d" % i, {"text": "", "audio": "", "meta": {},
                                        "bg": ("", ""), "at": time.time()})
        self.assertEqual(len(server._CUTS), server._CUT_MAX)
        # 留下的是最新的那批，最早的已经被挤掉
        self.assertNotIn("c0", server._CUTS)

    def test_concurrent_put_does_not_raise(self):
        import threading

        errors = []

        def worker(tag):
            try:
                for i in range(40):
                    server._put_cut("%s-%d" % (tag, i),
                                    {"text": "", "audio": "", "meta": {},
                                     "bg": ("", ""), "at": time.time()})
            except Exception as e:  # noqa: BLE001 - 线程里的异常要带回主线程
                errors.append(e)

        threads = [threading.Thread(target=worker, args=("t%d" % i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(server._CUTS), server._CUT_MAX)


class DanChangeBaselineTest(unittest.TestCase):
    """新成绩的「段位变动」要按「库里没有这一局」算基线。

    以前一律把这一局的旧 dan_value 换回去：新建那行的值是入库时按 MSD 兜底写的，
    和页面回填的 Sunny → Azusa → Roxy 差得开，于是新成绩常常一律显示成掉段。
    """

    KEY = "replay-new"
    FALLBACK = 16.0     # 入库时按 MSD 兜底写下的值，偏高

    def _rows(self):
        rows = [{"key": "base-%02d" % i, "dan_value": 8.0, "accuracy": 100.0,
                 "map_class": "rc", "is_me": 1, "played_at": "2026-01-01T00:00:00",
                 "artist": "", "title": "", "difficulty": ""} for i in range(25)]
        rows.append({"key": self.KEY, "dan_value": 13.0, "accuracy": 100.0,
                     "map_class": "rc", "is_me": 1, "played_at": "2026-02-01T00:00:00",
                     "artist": "", "title": "", "difficulty": ""})
        return rows

    def _change(self, fresh):
        with mock.patch.object(server, "_profile_from_config", return_value={}), \
                mock.patch.object(server.history, "all_sessions", return_value=self._rows()):
            return server._dan_change(self.KEY, self.FALLBACK, fresh=fresh)

    def test_fresh_run_counts_as_not_in_library(self):
        # 这局比库里其余 25 局都好，应该显示涨；拿兜底值当基线才会算成掉
        change = self._change(fresh=True)
        self.assertIsNotNone(change)
        self.assertGreater(change["delta"], 0)

    def test_reimport_compares_against_previous_value(self):
        # 重新导入老回放时，旧值才是真的"上一版"，此时应从 16 掉到 13
        change = self._change(fresh=False)
        self.assertIsNotNone(change)
        self.assertLess(change["delta"], 0)


class CardNameTest(unittest.TestCase):
    """导出图片的命名：成绩卡「序号_曲名_日期」、B50「B50_玩家_日期」。"""

    def test_score_name(self):
        self.assertEqual(
            server._card_name("score", title="Destiny", seq=7, today="2026-10-30"),
            "007_Destiny_2026-10-30.png")

    def test_score_name_carries_judge_tag(self):
        # 圈内把 ScoreV1 / ScoreV2 写成 SV1 / SV2，比 "ver.2" 这种说法清楚
        self.assertEqual(
            server._card_name("score", title="Destiny", seq=1, today="2026-10-30", judge="v2"),
            "001_Destiny_SV2_2026-10-30.png")
        self.assertEqual(
            server._card_name("score", title="Destiny", seq=1, today="2026-10-30", judge="v1"),
            "001_Destiny_SV1_2026-10-30.png")

    def test_classic_has_no_tag(self):
        # classic 是 stable 老回放那套混合口径，社区没有对应缩写，就不写标记
        self.assertEqual(
            server._card_name("score", title="Destiny", seq=1, today="2026-10-30", judge="classic"),
            "001_Destiny_2026-10-30.png")

    def test_b50_name(self):
        self.assertEqual(
            server._card_name("b50", ident="[Crz]Renjie Lan", today="2026-10-30"),
            "B50_[Crz]Renjie Lan_2026-10-30.png")

    def test_reserved_chars_become_underscores(self):
        # 曲名里带 / 或 : 很常见，不能让它把路径拆开，也不该像取基名那样丢前半截
        self.assertEqual(
            server._card_name("score", title="a/b:c*d?", seq=1, today="2026-10-30"),
            "001_a_b_c_d_2026-10-30.png")

    def test_empty_title_falls_back(self):
        self.assertEqual(server._card_name("score", title="", seq=1, today="2026-10-30"),
                         "001_成绩_2026-10-30.png")
        self.assertEqual(server._card_name("b50", ident="  ", today="2026-10-30"),
                         "B50_玩家_2026-10-30.png")

    def test_long_title_is_truncated(self):
        name = server._card_name("score", title="曲" * 200, seq=1, today="2026-10-30")
        self.assertLessEqual(len(name), 120)
        self.assertTrue(name.endswith(".png"))

    def test_seq_counts_only_numbered_files(self):
        with tempfile.TemporaryDirectory() as folder:
            for n in ("001_a.png", "007_b.png", "B50_x.png", "说明.txt"):
                open(os.path.join(folder, n), "wb").close()
            self.assertEqual(server._card_seq(folder), 8)

    def test_seq_starts_at_one_for_missing_folder(self):
        path = os.path.join(tempfile.gettempdir(), "card_no_such_folder_1234")
        self.assertEqual(server._card_seq(path), 1)

    def test_legacy_name_still_sanitized(self):
        # 老前端只传 name，路径穿越要在这里挡掉
        self.assertEqual(server._card_file_name("../../evil.png"), "evil.png")


class FallbackDanTest(unittest.TestCase):
    """重导入时的段位基线：库里只剩 MSD 兜底值，不能当"上一次的估算结果"。"""

    def test_matches_msd_estimate(self):
        fallback = server.dan.estimate(20)["dan"]
        self.assertTrue(server._is_fallback_dan({"msd": 20}, fallback))

    def test_backfilled_value_is_not_fallback(self):
        # 页面回填的是 Roxy 值，和 MSD 标定能差一两段
        self.assertFalse(server._is_fallback_dan({"msd": 20}, 6.2))

    def test_missing_fields_are_not_fallback(self):
        self.assertFalse(server._is_fallback_dan({}, 6.2))
        self.assertFalse(server._is_fallback_dan({"msd": 20}, None))
        self.assertFalse(server._is_fallback_dan({"msd": 0}, 1.0))


if __name__ == "__main__":
    unittest.main()
