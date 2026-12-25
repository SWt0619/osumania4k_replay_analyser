"""恶性 bug 修复回归测试。

覆盖本次排查修复的核心后端与打包边界问题：
  * V1 未按住长条在开局附近被误判成有分；
  * SQLite 并发迁移未提交导致的重复换算 / 锁库；
  * 离线 HTML 报告在曲名含反斜杠（\\o/、\\1）时崩 re.error，以及在线入口隐藏；
  * 马拉松回放超长血条字符串（>8KB）被拒绝；
  * 多曲包补音频超过 24 首时目标音频被截断或下错包落孤儿文件；
  * 谱面背景图路径穿越与 zip 路径穿越；
  * NPS 曲线在异常时间戳跨度下的桶数上限保护；
  * 断连次数超过 200 次时报告文案口径；
  * 缓存统计递归计入子目录；
  * 配置文件并发 merge 原子写；
  * 服务端辅助函数：LN B50 命名、无扩展名 lazer 谱面校验、ZIP 路径净化。
"""

from __future__ import annotations

import hashlib
import io
import lzma
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import server  # noqa: E402
from app.core import (  # noqa: E402
    analyze as analyze_mod,
    audio_fetch,
    cache_admin,
    config_store,
    history,
    mania_engine,
    osr,
    report,
)
from app.core.beatmap import judgement_windows, parse_osu_file  # noqa: E402
from app.core.report_html import build_report_html  # noqa: E402
from tests.helpers import _osu_string, osu_text  # noqa: E402


class ManiaEngineV1HoldTest(unittest.TestCase):
    """V1 模式下开局附近（end <= w50）从未按下的长条必须判 miss，不能吃 0 初始值拿分。"""

    def test_unpressed_hold_near_zero_is_miss(self):
        objects = [
            {"time": 40, "end": 110, "column": 0, "hold": True},
            {"time": 1000, "end": None, "column": 1, "hold": False},
        ]
        # 只打了第二个单点，完全没碰第一根长条
        frames = [(1000, 1 << 1), (1050, 0), (1500, 0)]
        sim = mania_engine.simulate(objects, frames, judgement_windows(8.0), score_v2=False, keys=4)
        self.assertEqual(sim.notes[0].judgement, "miss")
        self.assertEqual(sim.notes[1].judgement, "perfect")


class HistoryConcurrentMigrateTest(unittest.TestCase):
    """并发打开需要迁移的旧库时，迁移必须在锁内提交，绝不能对 dan_value 换算两次。"""

    def test_dan_scale_migration_runs_once_under_concurrency(self):
        tmp = tempfile.mkdtemp(prefix="hist_mig_")
        try:
            db = os.path.join(tmp, "history.db")
            conn = sqlite3.connect(db)
            conn.executescript(history.SCHEMA)
            for _col, sql in history.MIGRATIONS:
                conn.execute(sql)
            conn.execute(
                "INSERT INTO sessions(key, recorded_at, played_at, beatmap_md5, artist, title, "
                "difficulty, player, rate, score, accuracy, ur, dan_value, dan, msd, "
                "map_class, skill, pattern_label, patterns, is_me) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("k1", "2026-01-01T00:00:00", "2026-01-01T00:00:00", "", "A", "T",
                 "D", "P", 1.0, 900000, 97.5, 100.0, 11.0, "Beta", 25.0,
                 "rc", "jack", "Jack 70%", '[{"key":"stack","share":70}]', 1),
            )
            conn.execute("PRAGMA user_version = 0")
            conn.commit()
            conn.close()

            errors = []
            barrier = threading.Barrier(6)

            def worker():
                try:
                    barrier.wait()
                    c = history._connect(db)
                    c.close()
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            c = sqlite3.connect(db)
            val = c.execute("SELECT dan_value FROM sessions WHERE key = 'k1'").fetchone()[0]
            ver = c.execute("PRAGMA user_version").fetchone()[0]
            c.close()
            # 11.0 -> 10 + (11 - 10) * 2 = 12.0，绝不能变成 14.0
            self.assertAlmostEqual(val, 12.0, places=5)
            self.assertGreaterEqual(ver, history.SKILL_SPREAD_VERSION)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReportHtmlEdgeCaseTest(unittest.TestCase):
    """离线单文件报告：反斜杠曲名不崩、内联 logo、隐藏纯在线控件。"""

    def _payload(self, title=r"Backslash \o/ \1 \g<0>"):
        return {
            "ok": True,
            "beatmap": {"artist": "A", "title": title, "difficulty": r"D \2", "notes": 2, "keys": 4},
            "summary": {"accuracy": 95.0, "ur": 80.0, "maxCombo": 2},
            "notes": [
                {"t": 1000, "c": 0, "j": 0, "d": 0, "h": None, "rd": None, "e": 0, "sev": 0, "cat": None},
                {"t": 1200, "c": 1, "j": 0, "d": 2, "h": None, "rd": None, "e": 0, "sev": 0, "cat": None},
            ],
            "errors": [],
        }

    def test_backslashes_in_title_do_not_crash(self):
        page = build_report_html(self._payload())
        self.assertIn(r"\o/", page)
        self.assertIn(r"\1", page)
        self.assertIn("data:image/svg+xml;base64,", page)
        self.assertNotIn("/static/img/logo.svg", page)
        for tab in ("progress", "finder", "settings"):
            m = re.search(r'<button\b[^>]*\bdata-tab="%s"[^>]*>' % tab, page)
            self.assertIsNotNone(m, tab)
            self.assertIn("hidden", m.group(0), tab)
        for cid in ("judgeToggle", "btnCompare", "btnPlayalong", "playerControls"):
            m = re.search(r'<[a-z]+\b[^>]*\bid="%s"[^>]*>' % cid, page)
            self.assertIsNotNone(m, cid)
            self.assertIn("hidden", m.group(0), cid)


class OsrMarathonHpGraphTest(unittest.TestCase):
    """马拉松/段位回放的血条曲线可能超过 8KB，不能被字符串长度上限误杀。"""

    def test_long_hp_graph_parses_and_reads_key(self):
        tmp = tempfile.mkdtemp(prefix="osr_hp_")
        try:
            bmd5 = "1" * 32
            rmd5 = "2" * 32
            hp = ",".join("%d|0.95" % (i * 1000) for i in range(2500))  # ~25 KB
            self.assertGreater(len(hp), 20000)
            packed = lzma.compress(b"-12345|0|0|0,1000|1|0|0,50|0|0|0,", format=lzma.FORMAT_ALONE)
            buf = io.BytesIO()
            buf.write(bytes([3]))
            buf.write(struct.pack("<i", 20140721))
            buf.write(_osu_string(bmd5))
            buf.write(_osu_string("MarathonPlayer"))
            buf.write(_osu_string(rmd5))
            for c in (1000, 10, 2, 500, 5, 1):
                buf.write(struct.pack("<H", c))
            buf.write(struct.pack("<i", 950000))
            buf.write(struct.pack("<H", 800))
            buf.write(bytes([0]))
            buf.write(struct.pack("<i", 0))
            buf.write(_osu_string(hp))
            buf.write(struct.pack("<q", 0))
            buf.write(struct.pack("<i", len(packed)))
            buf.write(packed)

            path = os.path.join(tmp, "marathon.osr")
            with open(path, "wb") as f:
                f.write(buf.getvalue())

            rep = osr.parse_osr(path)
            self.assertEqual(rep.beatmap_md5, bmd5)
            self.assertEqual(rep.replay_md5, rmd5)
            self.assertEqual(osr.read_replay_key(path), (rmd5, bmd5))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AudioHarvestPriorityTest(unittest.TestCase):
    """超过 24 首的大包里目标排在最后时必须优先抽出，下错包时不得落盘孤儿音频。"""

    def test_target_beyond_limit_is_extracted_first(self):
        tmp = tempfile.mkdtemp(prefix="harvest_")
        try:
            osz = os.path.join(tmp, "danpack.osz")
            audio_dir = os.path.join(tmp, "audio")
            os.makedirs(audio_dir, exist_ok=True)
            target_md5 = ""
            with zipfile.ZipFile(osz, "w") as z:
                for i in range(30):
                    audio_name = "song_%02d.mp3" % i
                    txt = osu_text([(1000, 0, None)], title="S%02d" % i, version="V%02d" % i)
                    txt = txt.replace("AudioFilename: audio.mp3", "AudioFilename: " + audio_name)
                    raw = txt.encode("utf-8")
                    if i == 29:
                        target_md5 = hashlib.md5(raw).hexdigest()
                    z.writestr("map_%02d.osu" % i, raw)
                    z.writestr(audio_name, ("FAKEAUDIO_%02d" % i).encode("ascii"))

            ok, maps = audio_fetch._harvest_audio(osz, audio_dir, target_md5)
            self.assertTrue(ok)
            self.assertIn(target_md5, maps)
            self.assertTrue(os.path.isfile(os.path.join(audio_dir, maps[target_md5])))

            # 下错包时应立即失败，且不往 audio_dir2 落任何文件
            audio_dir2 = os.path.join(tmp, "audio2")
            os.makedirs(audio_dir2, exist_ok=True)
            ok2, maps2 = audio_fetch._harvest_audio(osz, audio_dir2, "f" * 32)
            self.assertFalse(ok2)
            self.assertEqual(maps2, {})
            self.assertEqual(os.listdir(audio_dir2), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class BeatmapBackgroundPathSafetyTest(unittest.TestCase):
    """背景图路径必须留在谱面目录内，拦截 .. 穿越与绝对路径。"""

    def test_blocks_traversal_and_absolute_paths(self):
        tmp = tempfile.mkdtemp(prefix="bm_bg_")
        try:
            secret = os.path.join(tmp, "secret.png")
            with open(secret, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
            sub = os.path.join(tmp, "mapset")
            nested = os.path.join(sub, "bg")
            os.makedirs(nested, exist_ok=True)
            legit = os.path.join(nested, "cover.jpg")
            with open(legit, "wb") as f:
                f.write(b"\xff\xd8\xff")

            for bad_ref in ("../secret.png", "..\\secret.png", secret):
                p = os.path.join(sub, "bad.osu")
                txt = osu_text([(1000, 0, None)]).replace('"bg.jpg"', '"%s"' % bad_ref)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(txt)
                self.assertEqual(parse_osu_file(p).background_path, "", bad_ref)

            p_ok = os.path.join(sub, "good.osu")
            txt_ok = osu_text([(1000, 0, None)]).replace('"bg.jpg"', '"bg/cover.jpg"')
            with open(p_ok, "w", encoding="utf-8") as f:
                f.write(txt_ok)
            self.assertEqual(os.path.abspath(parse_osu_file(p_ok).background_path), os.path.abspath(legit))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AnalyzeNpsSeriesCapTest(unittest.TestCase):
    """异常超大时间跨度下，_nps_series 必须限制桶数，不能分配数千万元素。"""

    def test_extreme_span_is_capped(self):
        class _Note:
            def __init__(self, t):
                self.note_time = t

        res = analyze_mod._nps_series([_Note(1000.0), _Note(2000.0)], 0.0, 1e11)
        self.assertLessEqual(len(res["points"]), analyze_mod.TIMELINE_MAX_BUCKETS + 2)
        self.assertGreater(res["bucket"], analyze_mod.NPS_WINDOW_MS)


class ReportComboTotalTest(unittest.TestCase):
    """comboBreaks 列表被截断到 200 条时，报告文案仍应显示 summary 里的真实总断连次数。"""

    def test_uses_summary_total_breaks(self):
        payload = {
            "summary": {"accuracy": 85.0, "accuracyV1": 85.0, "ur": 140.0, "comboBreaks": 350, "medianDelta": 0.0},
            "beatmap": {"notes": 2000, "holds": 0, "duration": 120000},
            "categories": {"counts": {"ability": 50, "rhythm": 10, "distraction": 5, "slip": 5}, "total": 70},
            "comboBreaks": [{"t": 65000, "column": 2, "cause": "miss"}] * 200,
            "patterns": [],
            "sections": [],
            "errors": [],
        }
        ev = report.build_evaluation(payload, dan_value=7.0)
        joined = "\n".join(ev.get("paragraphs") or [])
        self.assertIn("350 次", joined)


class CacheAdminRecursiveSizeTest(unittest.TestCase):
    """folder_size 必须递归计入子目录里的临时分片。"""

    def test_counts_nested_subdirs(self):
        tmp = tempfile.mkdtemp(prefix="cache_sz_")
        try:
            nested = os.path.join(tmp, "chunks", "sess01")
            os.makedirs(nested, exist_ok=True)
            with open(os.path.join(nested, "00000.part"), "wb") as f:
                f.write(b"x" * 1234)
            with open(os.path.join(nested, "00001.part"), "wb") as f:
                f.write(b"y" * 766)
            size, files = cache_admin.folder_size(os.path.join(tmp, "chunks"))
            self.assertEqual(size, 2000)
            self.assertEqual(files, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ConfigStoreConcurrentMergeTest(unittest.TestCase):
    """多线程并发 merge config.json 不得丢键或撞临时文件。"""

    def test_parallel_merges_preserve_all_keys(self):
        tmp = tempfile.mkdtemp(prefix="cfg_race_")
        try:
            errors = []
            barrier = threading.Barrier(10)

            def work(i):
                try:
                    barrier.wait()
                    config_store.merge({"k%d" % i: i}, cache_dir=tmp)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=work, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            got = config_store.read(tmp)
            for i in range(10):
                self.assertEqual(got.get("k%d" % i), i)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ServerHelpersBugfixTest(unittest.TestCase):
    """服务端辅助逻辑：LN B50 命名、无扩展名 lazer 谱面校验、ZIP 路径净化与 osu! 图标。"""

    def test_ln_b50_card_name(self):
        self.assertEqual(
            server._card_name("b50", ident="Player", today="2026-10-30", scope="ln"),
            "LN_B50_Player_2026-10-30.png",
        )
        self.assertEqual(
            server._card_name("b50", ident="Player", today="2026-10-30", scope="rc"),
            "B50_Player_2026-10-30.png",
        )

    def test_valid_beatmap_path_accepts_extensionless_lazer_osu(self):
        tmp = tempfile.mkdtemp(prefix="lazer_bm_")
        try:
            lazer_osu = os.path.join(tmp, "a1b2c3d4e5f6")
            with open(lazer_osu, "w", encoding="utf-8") as f:
                f.write(osu_text([(1000, 0, None)]))
            lazer_bin = os.path.join(tmp, "deadbeef0000")
            with open(lazer_bin, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nrandomdata")
            self.assertTrue(server._valid_beatmap_path(lazer_osu))
            self.assertFalse(server._valid_beatmap_path(lazer_bin))
            self.assertFalse(server._valid_beatmap_path(os.path.join(tmp, "missing.osu")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_safe_zip_relpath(self):
        self.assertEqual(server._safe_zip_relpath("bg/cover.jpg"), "bg/cover.jpg")
        self.assertEqual(server._safe_zip_relpath("../evil.jpg"), "")
        self.assertEqual(server._safe_zip_relpath(r"a\..\..\evil.jpg"), "")
        self.assertEqual(server._safe_zip_relpath("C:\\Windows\\win.ini"), "")

    def test_favicon_matches_osu_pink(self):
        self.assertIn(b"#ff66aa", server.FAVICON)


if __name__ == "__main__":
    unittest.main()
