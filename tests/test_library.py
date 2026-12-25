"""曲库索引：增量缓存、MD5 冲突取舍、跨目录找音频。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import library as lib_mod  # noqa: E402
from app.core import osu_dirs  # noqa: E402
from app.core.library import Library, _looks_like_osu  # noqa: E402
from tests.helpers import osu_text  # noqa: E402


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_lib_")
        self.songs = os.path.join(self.tmp, "Songs")
        self.cache = os.path.join(self.tmp, "index.json")
        # 别让测试去扫本机真实的 osu! 目录
        self.patches = [
            mock.patch.object(lib_mod, "default_songs_roots", return_value=[]),
            mock.patch.object(lib_mod, "detected_songs_roots", return_value=[]),
            mock.patch.object(lib_mod, "default_export_roots", return_value=[]),
            mock.patch.object(lib_mod, "default_lazer_file_roots", return_value=[]),
            # 显式根会读本机的 config.json，测试里必须断掉，否则会去扫真实的曲库
            mock.patch.object(lib_mod, "_explicit_roots", return_value=[]),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_set(self, name, count, audio=False):
        d = os.path.join(self.songs, name)
        os.makedirs(d, exist_ok=True)
        for i in range(count):
            text = osu_text([(1000, 0, None), (1200, 1, None)],
                            title=name.split(" ", 1)[-1], version="diff%d" % i)
            with open(os.path.join(d, "diff%d.osu" % i), "w", encoding="utf-8") as f:
                f.write(text)
        if audio:
            with open(os.path.join(d, "audio.mp3"), "wb") as f:
                f.write(b"ID3")
        return d

    def test_build_indexes_osu_files(self):
        self._make_set("1 Alpha", 2)
        lib = Library()
        lib.build(self.songs, cache_path=self.cache)
        self.assertEqual(len(lib.entries), 2)
        st = lib.stats()
        self.assertEqual(st["count"], 2)
        self.assertEqual(st["scanned"], 2)
        self.assertEqual(st["hashed"], 2)
        self.assertTrue(os.path.isfile(self.cache))

    def test_merges_other_explicit_root(self):
        """设置页同时填了 stable 和 lazer：两边谱面都要进索引，不能只认第一个。"""
        a = os.path.join(self.tmp, "stable", "Songs")
        b = os.path.join(self.tmp, "lazer", "Songs")
        for root, name in ((a, "1 Alpha"), (b, "2 Beta")):
            d = os.path.join(root, name)
            os.makedirs(d, exist_ok=True)
            text = osu_text([(1000, 0, None)], title=name.split(" ", 1)[-1], version="diff")
            with open(os.path.join(d, "diff.osu"), "w", encoding="utf-8") as f:
                f.write(text)
        with mock.patch.object(lib_mod, "_explicit_roots", return_value=[a, b]):
            lib = Library()
            lib.build(a, cache_path=self.cache)
        self.assertEqual(len(lib.entries), 2, "第二个显式根没被扫描")
        self.assertEqual({os.path.dirname(os.path.dirname(e.path)) for e in lib.entries}, {a, b})

    def test_cache_is_reused(self):
        self._make_set("1 Alpha", 2)
        Library().build(self.songs, cache_path=self.cache)
        second = Library()
        second.build(self.songs, cache_path=self.cache)
        self.assertEqual(second.reused_files, 2)
        self.assertEqual(second.hashed_files, 0)

    def test_changed_file_is_rehashed(self):
        d = self._make_set("1 Alpha", 1)
        Library().build(self.songs, cache_path=self.cache)
        path = os.path.join(d, "diff0.osu")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n// changed\n")
        second = Library()
        second.build(self.songs, cache_path=self.cache)
        self.assertEqual(second.hashed_files, 1)

    def test_ensure_fresh_picks_up_new_downloads(self):
        """中途下了一张新图，不必等索引 TTL 过期就该能查到。

        用户的真实路径：网页推了一张图 → 下载 → 打完拖回放进来分析，
        索引是之前建的（有 1 小时 TTL），不刷新就会一直说"曲库里没有这张谱面"。
        """
        self._make_set("100 Alpha", 1)
        lib = Library()
        lib.build(self.songs, cache_path=self.cache)
        self.assertEqual(lib.ensure_fresh(), False)      # 没变化 → 不重建

        self._make_set("200 Beta", 2)                    # 模拟刚下载完一张新图
        self.assertEqual(len(lib.entries), 1)
        self.assertTrue(lib.ensure_fresh())              # 检测到变化 → 重建
        self.assertEqual(len(lib.entries), 3)

    def test_ensure_fresh_sees_new_lazer_download(self):
        """lazer 下载的图落在 files/<x>/<xx>/ 里，父目录 mtime 不会变。

        只看 Songs 的指纹会一直说"没变化"，索引就一直缺这张图 ——
        这正是"lazer 里刚下完图、导入回放却提示找不到谱面"的成因。
        """
        store = os.path.join(self.tmp, "lazer", "files")
        deep = os.path.join(store, "a", "ab")
        os.makedirs(deep)
        p1 = os.path.join(deep, "ab" + "0" * 62)
        with open(p1, "w", encoding="utf-8") as f:
            f.write(osu_text([(1000, 0, None)], title="Alpha", version="diff"))

        with mock.patch.object(lib_mod, "default_lazer_file_roots", return_value=[store]):
            lib = Library()
            lib.build(self.songs, cache_path=self.cache)
            self.assertEqual(len(lib.entries), 1)
            self.assertFalse(lib.ensure_fresh())

            # 再下一张：写进同一个第二层目录，store 与第一层的 mtime 都不变。
            # 文件系统 mtime 精度到秒，测试里连着写两次会落在同一秒，
            # 所以显式把叶目录的时间往前推，模拟"过一会儿才下载"。
            with open(os.path.join(deep, "ab" + "1" * 62), "w", encoding="utf-8") as f:
                f.write(osu_text([(2000, 0, None)], title="Beta", version="diff"))
            later = time.time() + 5
            os.utime(deep, (later, later))
            self.assertTrue(lib.ensure_fresh(), "lazer 文件库里的新图没被注意到")
            self.assertEqual(len(lib.entries), 2)

    def test_same_dir_from_two_sources_is_scanned_once(self):
        """同一个目录既被手填又被自动探测到，只能收一份。

        不去重的话索引里会多出一整份重复条目，右上角的谱面数也跟着虚高
        （本机实测多出 652 张）。
        """
        self._make_set("1 Alpha", 1)
        with mock.patch.object(lib_mod, "_explicit_roots", return_value=[self.songs]), \
                mock.patch.object(lib_mod, "detected_songs_roots", return_value=[self.songs]):
            lib = Library()
            lib.build(self.songs, cache_path="")
        self.assertEqual(len(lib.entries), 1)   # 一张谱面，不是重复的两张

    def test_non_beatmap_files_are_remembered(self):
        """lazer 文件库里的音频/图片记进"不是谱面"的负缓存，重扫时直接跳过。"""
        store = os.path.join(self.tmp, "lazer", "files")
        deep = os.path.join(store, "a", "ab")
        os.makedirs(deep)
        with open(os.path.join(deep, "ab" + "0" * 62), "w", encoding="utf-8") as f:
            f.write(osu_text([(1000, 0, None)], title="Alpha", version="diff"))
        junk = os.path.join(deep, "ab" + "2" * 62)
        with open(junk, "wb") as f:
            f.write(b"\x00\x01\x02not a beatmap at all")

        with mock.patch.object(lib_mod, "default_lazer_file_roots", return_value=[store]):
            lib = Library()
            lib.build(self.songs, cache_path=self.cache)
            self.assertEqual(len(lib.entries), 1)
            self.assertIn(junk, lib._skipped)

            again = Library()
            again.build(self.songs, cache_path=self.cache)
            self.assertIn(junk, again._skipped, "负缓存没从磁盘读回来")
            self.assertEqual(len(again.entries), 1)

    def test_find_by_md5(self):
        self._make_set("1 Alpha", 1)
        lib = Library()
        lib.build(self.songs, cache_path="")
        md5 = lib.entries[0].md5_raw
        self.assertIsNotNone(lib.find(md5))
        self.assertIsNotNone(lib.find(md5.upper()))
        self.assertIsNone(lib.find("0" * 32))
        self.assertIsNone(lib.find(""))

    def test_search_by_name_and_metadata(self):
        self._make_set("1 Alpha", 1)
        lib = Library()
        lib.build(self.songs, cache_path="")
        self.assertEqual(len(lib.search("alpha")), 1)
        self.assertEqual(len(lib.search("")), 1)
        self.assertEqual(len(lib.search("nothing-here")), 0)

    def test_md5_conflict_prefers_copy_with_audio(self):
        a = self._make_set("1 Alpha", 1, audio=False)
        shutil.move(a, os.path.join(self.songs, "files", "ab"))
        b = os.path.join(self.songs, "99 Alpha copy")
        os.makedirs(b)
        shutil.copy(os.path.join(self.songs, "files", "ab", "diff0.osu"), b)
        with open(os.path.join(b, "audio.mp3"), "wb") as f:
            f.write(b"ID3")
        lib = Library()
        lib.build(self.songs, cache_path="")
        entry = lib.find(lib.entries[0].md5_raw)
        self.assertEqual(os.path.dirname(entry.path), b)

    def test_find_audio_by_set_id(self):
        # 同图集（目录名以 set id 开头）的另一份有音频，没音频的那份也能借到
        a = self._make_set("123456 Alpha", 1, audio=True)
        b = os.path.join(self.songs, "123456 Alpha other")
        os.makedirs(b)
        target = os.path.join(b, "x.osu")
        with open(target, "w", encoding="utf-8") as f:
            f.write(osu_text([(1000, 0, None)], title="Alpha"))
        self.assertTrue(os.path.isfile(os.path.join(a, "audio.mp3")))
        lib = Library()
        lib.build(self.songs, cache_path="")
        self.assertTrue(lib.find_audio(target).endswith("audio.mp3"))

    def test_find_audio_missing_returns_empty(self):
        lib = Library()
        lib.build(self.songs, cache_path="")
        self.assertEqual(lib.find_audio(""), "")
        self.assertEqual(lib.find_audio(os.path.join(self.songs, "nope.osu")), "")


class SongsRootPriorityTest(unittest.TestCase):
    """--songs（环境变量）与 config.json 的 songsRoot 都要真的生效。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_roots_")
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop("MANIA_SONGS_ROOT", None)
        osu_dirs.reset_cache()

    def tearDown(self):
        self.env.stop()
        osu_dirs.reset_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_env_songs_root_wins(self):
        os.environ["MANIA_SONGS_ROOT"] = self.tmp
        self.assertEqual(osu_dirs.default_songs_roots()[0], self.tmp)

    def test_config_songs_root_is_used(self):
        cfg_path = os.path.join(self.tmp, "config.json")
        with mock.patch.object(osu_dirs.config_store, "path_of", return_value=cfg_path):
            osu_dirs.config_store.write({"songsRoot": self.tmp})
            osu_dirs.reset_cache()
            self.assertEqual(osu_dirs.default_songs_roots()[0], self.tmp)


class LazerStoreTest(unittest.TestCase):
    def test_looks_like_osu_sniffs_content(self):
        d = tempfile.mkdtemp(prefix="score_lazer_")
        try:
            good = os.path.join(d, "abcdef0123456789")
            with open(good, "w", encoding="utf-8") as f:
                f.write(osu_text([(1000, 0, None)]))
            bad = os.path.join(d, "1111222233334444")
            with open(bad, "wb") as f:
                f.write(b"\x89PNG not a beatmap")
            self.assertTrue(_looks_like_osu(good))
            self.assertFalse(_looks_like_osu(bad))
            self.assertFalse(_looks_like_osu(os.path.join(d, "missing")))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class HighStarFilterTest(unittest.TestCase):
    def _write(self, d, bid, version):
        p = os.path.join(d, "a.osu")
        with open(p, "w", encoding="utf-8") as f:
            f.write("osu file format v14\n\n[Metadata]\n")
            f.write("BeatmapID:%d\nVersion:%s\n" % (bid, version))
        return p

    def test_match_by_bid_and_version(self):
        d = tempfile.mkdtemp(prefix="star_filter_")
        try:
            p = self._write(d, 123, "Hard")
            high = {123: {"hard"}}
            self.assertTrue(lib_mod._is_high_star(p, high))
            # 同一个图包、不同难度：不能误伤
            self.assertFalse(lib_mod._is_high_star(p, {123: {"insane"}}))
            # 不同图包
            self.assertFalse(lib_mod._is_high_star(p, {456: {"hard"}}))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_missing_metadata_is_kept(self):
        d = tempfile.mkdtemp(prefix="star_filter_")
        try:
            p = os.path.join(d, "b.osu")
            with open(p, "w", encoding="utf-8") as f:
                f.write("osu file format v14\n\n[Metadata]\nTitle:x\n")
            self.assertFalse(lib_mod._is_high_star(p, {123: {"hard"}}))
        finally:
            shutil.rmtree(d, ignore_errors=True)



class ScanProgressTest(unittest.TestCase):
    """扫描进度必须报"张数"，不是"走过的文件数"。

    早先每走 64 个文件加 64，一首歌的音频、背景图、视频全算进去，
    两千张图的曲库会报出一万多，和右上角最后的张数对不上，用户会以为漏扫了。
    """

    def test_ticks_count_charts_not_files(self):
        tmp = tempfile.mkdtemp(prefix="score_tick_")
        try:
            folder = os.path.join(tmp, "123 Artist - Song")
            os.makedirs(folder)
            body = osu_text([(1000, 0, None)])
            for name in ("a.osu", "b.osu"):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write(body)
            for name in ("audio.mp3", "bg.jpg", "video.mp4", "readme.txt"):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write("x")

            ticks = []
            found, _ = lib_mod._scan_regular(tmp, {}, on_tick=ticks.append)
            self.assertEqual(len(found), 2)
            self.assertEqual(sum(ticks), 2)
            self.assertEqual(ticks, [1, 1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

class LazerRootFallbackTest(unittest.TestCase):
    """纯 lazer 机器没有 Songs 时，曲库根要退到数据目录本身（issue #7）。

    现行 osu!lazer 不再建 Songs，谱面全在 files/ 里。只认 Songs 的话
    default_songs_roots() 是空的，索引根本不会开始建，玩家怎么填路径都提示
    「找不到曲库」——而且填的那个目录其实是对的。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_lazer_root_")
        self.patches = [
            mock.patch.object(osu_dirs, "config_lazer_dir", return_value=self.tmp),
            mock.patch.object(osu_dirs, "config_stable_dir", return_value=""),
            mock.patch.object(osu_dirs, "detected_songs_roots", return_value=[]),
            mock.patch.object(osu_dirs, "_config_songs_root", return_value=[]),
        ]
        for p in self.patches:
            p.start()
        os.environ.pop("MANIA_SONGS_ROOT", None)
        osu_dirs.reset_cache()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        osu_dirs.reset_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_data_dir_becomes_root_without_songs(self):
        os.makedirs(os.path.join(self.tmp, "files"))
        self.assertEqual(osu_dirs.default_songs_roots(), [self.tmp])

    def test_songs_still_wins_when_it_exists(self):
        songs = os.path.join(self.tmp, "Songs")
        os.makedirs(songs)
        self.assertEqual(osu_dirs.default_songs_roots(), [songs])


class LazerDirAsRootTest(unittest.TestCase):
    """把 lazer 数据目录当根时，files/ 里的哈希谱面要真的被扫到。"""

    def test_hash_blob_is_indexed(self):
        tmp = tempfile.mkdtemp(prefix="score_lazer_build_")
        try:
            deep = os.path.join(tmp, "files", "ab")
            os.makedirs(deep)
            with open(os.path.join(deep, "3959b48b" * 8), "w", encoding="utf-8") as f:
                f.write(osu_text([(1000, 0, None)]))
            with mock.patch.object(lib_mod, "_explicit_roots", return_value=[]),                     mock.patch.object(lib_mod, "detected_songs_roots", return_value=[]),                     mock.patch.object(lib_mod, "default_export_roots", return_value=[]),                     mock.patch.object(lib_mod, "default_lazer_file_roots",
                                      return_value=[os.path.join(tmp, "files")]):
                lib = Library()
                lib.build(tmp, force=True, cache_path="")
            self.assertEqual(len(lib.entries), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
