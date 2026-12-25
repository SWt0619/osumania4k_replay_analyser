"""回放存档：成长页点一局要能找回当时的 .osr，找不到要老实说找不到。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import osr, replay_store  # noqa: E402
from tests.helpers import osr_bytes, write  # noqa: E402


class ReplayKeyTest(unittest.TestCase):
    """只读头就能拿到两个哈希，不必解压帧。"""

    def test_reads_both_hashes(self):
        path = write(osr_bytes([(1000, 1)], beatmap_md5="beef" * 8), ".osr")
        got = osr.read_replay_key(path)
        self.assertIsNotNone(got)
        self.assertEqual(got[1], "beef" * 8)
        self.assertTrue(got[0])

    def test_broken_file_is_none(self):
        path = write(b"not an osr at all", ".osr")
        self.assertIsNone(osr.read_replay_key(path))

    def test_missing_file_is_none(self):
        self.assertIsNone(osr.read_replay_key(os.path.join(tempfile.gettempdir(), "不存在.osr")))


class ArchiveTest(unittest.TestCase):
    KEY = "ab" * 16

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_replay_store_")
        self._old = replay_store.ARCHIVE_DIR
        replay_store.ARCHIVE_DIR = os.path.join(self.tmp, "replays")

    def tearDown(self):
        replay_store.ARCHIVE_DIR = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bad_key_is_rejected(self):
        # 顺手挡掉路径穿越：key 只认 16~40 位十六进制
        for bad in ("../../etc/passwd", "", "zz" * 16, "ab" * 7 + "a"):
            with self.subTest(bad=bad):
                self.assertEqual(replay_store.archive_path(bad), "")
                self.assertFalse(replay_store.save(bad, "x"))
                self.assertIsNone(replay_store.find(bad))

    def test_short_sha1_prefix_is_accepted(self):
        # replayMd5 为空的老回放退回文件 sha1 前 16 位：这批也要能存、能点开，
        # 否则 B50 里点它们只会得到「回放编号不完整」
        key = "ab" * 8
        src = write(osr_bytes([(1000, 1)]), ".osr")
        self.assertTrue(replay_store.save(key, src))
        self.assertEqual(os.path.basename(replay_store.find(key)), key + ".osr")

    def test_save_then_find_hits_archive(self):
        src = write(osr_bytes([(1000, 1)]), ".osr")
        self.assertTrue(replay_store.save(self.KEY, src))
        got = replay_store.find(self.KEY)
        self.assertEqual(os.path.basename(got), self.KEY + ".osr")
        self.assertTrue(os.path.isfile(got))

    def test_save_is_idempotent(self):
        src = write(osr_bytes([(1000, 1)]), ".osr")
        self.assertTrue(replay_store.save(self.KEY, src))
        first = os.path.getmtime(replay_store.archive_path(self.KEY))
        self.assertTrue(replay_store.save(self.KEY, src))
        self.assertEqual(os.path.getmtime(replay_store.archive_path(self.KEY)), first)

    def test_scan_fallback_copies_into_archive(self):
        # 存档里没有这份（老记录），但导出目录里还躺着 —— 认出来并存一份
        folder = os.path.join(self.tmp, "exports")
        os.makedirs(folder)
        src = write(osr_bytes([(1000, 1)]), ".osr", directory=folder)
        with mock.patch.object(replay_store, "_scan_dirs", return_value=[folder]), \
                mock.patch.object(replay_store.osr, "read_replay_key",
                                  return_value=(self.KEY, "0" * 32)):
            got = replay_store.find(self.KEY)
        self.assertEqual(got, src)
        self.assertTrue(os.path.isfile(replay_store.archive_path(self.KEY)))

    def test_unknown_key_returns_none(self):
        with mock.patch.object(replay_store, "_scan_dirs", return_value=[]):
            self.assertIsNone(replay_store.find(self.KEY))


if __name__ == "__main__":
    unittest.main()
