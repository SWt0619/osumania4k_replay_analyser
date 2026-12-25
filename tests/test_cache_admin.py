"""缓存统计与清理：设置页那块「缓存」背后的纯函数。

重点不在"能删文件"，而在于**只删该删的**：音频目录里既有正常音频，
也有下载中断留下的 `.part` / `.pN` 碎片，两者混在一起，规则写错就会把
用户刚下好的音频一起清掉，或者把几个 G 的碎片当成正常文件一直留着。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import cache_admin  # noqa: E402


class CacheAdminTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cache_admin_")
        for name in ("audio", "chunks", "uploads", "downloads"):
            os.makedirs(os.path.join(self.tmp, name), exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, folder: str, name: str, size: int) -> str:
        path = os.path.join(self.tmp, folder, name)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        return path

    def test_stats_counts_files_and_bytes(self):
        self._write("audio", "a.mp3", 100)
        self._write("audio", "b.mp3", 50)
        self._write("chunks", "c.bin", 25)
        result = cache_admin.stats(self.tmp)
        by_name = {item["name"]: item for item in result["items"]}
        self.assertEqual((by_name["audio"]["bytes"], by_name["audio"]["files"]), (150, 2))
        self.assertEqual(by_name["chunks"]["bytes"], 25)
        self.assertEqual(result["total"], 175)

    def test_stats_tolerates_missing_folder(self):
        shutil.rmtree(os.path.join(self.tmp, "audio"))
        result = cache_admin.stats(self.tmp)
        by_name = {item["name"]: item for item in result["items"]}
        self.assertEqual(by_name["audio"]["bytes"], 0)
        self.assertEqual(by_name["audio"]["files"], 0)

    def test_clean_removes_only_requested(self):
        self._write("audio", "a.mp3", 100)
        keep = self._write("chunks", "c.bin", 25)
        result = cache_admin.clean(self.tmp, ["audio", "nope"])
        # 拼错的名字直接忽略：不能让一个手滑的参数把整个 _cache 清掉
        self.assertEqual(result["names"], ["audio"])
        self.assertEqual(result["freed"], 100)
        self.assertEqual(result["removed"], 1)
        self.assertFalse(os.listdir(os.path.join(self.tmp, "audio")))
        self.assertTrue(os.path.isfile(keep))

    def test_clean_drops_nested_dirs(self):
        nested = os.path.join(self.tmp, "audio", "sub")
        os.makedirs(nested)
        with open(os.path.join(nested, "x.mp3"), "wb") as f:
            f.write(b"x" * 10)
        result = cache_admin.clean(self.tmp, ["audio"])
        self.assertEqual(result["freed"], 10)
        self.assertFalse(os.path.exists(nested))

    def test_sweep_parts_only_drops_fragments(self):
        keep = self._write("audio", "song.mp3", 10)
        self._write("audio", "x.123.456.osz.part", 10)
        self._write("audio", "y.123.456.p3", 10)
        self._write("audio", "z.osz.part", 10)
        self.assertEqual(cache_admin.sweep_parts(self.tmp), 3)
        self.assertTrue(os.path.isfile(keep))

    def test_sweep_keeps_real_audio(self):
        keep = self._write("audio", "track.ogg", 10)
        self.assertEqual(cache_admin.sweep_parts(self.tmp), 0)
        self.assertTrue(os.path.isfile(keep))


if __name__ == "__main__":
    unittest.main()
