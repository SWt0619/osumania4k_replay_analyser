"""每局摘要存档：写入、去重、补段位、坏数据不抛。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import history  # noqa: E402


def sample(key="replay-1", **over):
    data = {
        "ok": True,
        "version": "1.4.1",
        "replay": {
            "replayMd5": key, "fileHash": "file-" + key, "beatmapMd5": "bm-md5",
            "date": "2026-10-21 15:00", "score": 912345, "maxCombo": 1234,
            "mods": "DT", "rate": 1.5,
        },
        "beatmap": {
            "artist": "Artist", "title": "Title", "difficulty": "Insane",
            "beatmapId": 11, "beatmapSetId": 22,
        },
        "summary": {
            "accuracy": 98.25, "ur": 96.4, "maxCombo": 1234,
            "counts": {"perfect": 900, "great": 80, "good": 3, "ok": 1, "meh": 0, "miss": 2},
        },
        "categories": {"counts": {"ability": 3, "rhythm": 1}},
        "patternShare": [{"key": "cut", "share": 61.2}, {"key": "stack", "share": 20.1}],
        "msd": {"overall": 18.75},
    }
    data.update(over)
    return data


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "history.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_and_read(self):
        self.assertTrue(history.record(sample(), self.db))
        rows = history.recent(10, self.db)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["title"], "Title")
        self.assertEqual(row["accuracy"], 98.25)
        self.assertEqual(row["counts"]["perfect"], 900)
        self.assertEqual(row["msd"], 18.75)
        self.assertEqual(row["played_at"], "2026-10-21T15:00:00")

    def test_duplicate_keeps_first(self):
        self.assertTrue(history.record(sample(), self.db))
        changed = sample()
        changed["summary"]["accuracy"] = 90.0
        self.assertFalse(history.record(changed, self.db))
        self.assertEqual(history.recent(10, self.db)[0]["accuracy"], 98.25)

    def test_stores_group_not_subclass(self):
        """map_class 存大类。细类 stack/tech 也是 RC，存进去会让评估把它当 LN 排除。"""
        data = sample()
        data["mapClass"] = {"key": "stack", "group": "rc", "label": "Jack", "lnShare": 2.0}
        self.assertTrue(history.record(data, self.db))
        self.assertEqual(history.recent(10, self.db)[0]["map_class"], "rc")

    def test_duplicate_refreshes_classification(self):
        """老记录分类错了，重新导入同一份回放要能纠正（hybrid 不再混进评估）。"""
        data = sample()
        data["mapClass"] = {"key": "tech", "group": "rc", "label": "Tech", "lnShare": 1.0}
        self.assertTrue(history.record(data, self.db))
        row = history.recent(10, self.db)[0]
        self.assertEqual(row["map_class"], "rc")
        self.assertTrue(row["skill"])          # RC 图有练法

        # 同一份回放，按新规则算出是 hybrid
        fixed = sample()
        fixed["mapClass"] = {"key": "hybrid", "group": "hybrid", "label": "Hybrid", "lnShare": 40.1}
        self.assertFalse(history.record(fixed, self.db))   # 去重：不新增行
        row = history.recent(10, self.db)[0]
        self.assertEqual(row["map_class"], "hybrid")
        self.assertIsNone(row["skill"])                    # LN/Hybrid 不给 RC 练法
        self.assertEqual(len(history.recent(10, self.db)), 1)

    def test_migration_normalizes_legacy_class(self):
        """老库里 map_class 存的是 stack/spam 这类细类，打开时要归到 rc。"""
        history.record(sample(), self.db)
        import sqlite3
        import unittest.mock as mock

        from app.core import library as lib_mod

        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE sessions SET map_class = 'spam'")
            conn.execute("PRAGMA user_version = 2")   # 假装还没跑过这次修复
            conn.commit()
        finally:
            conn.close()          # 不关的话 Windows 上临时目录删不掉

        # 迁移会按 MD5 去曲库找谱面；测试里给个空曲库，走"只按键型构成"那条路
        with mock.patch.object(lib_mod, "get_library", lambda *a, **k: None):
            conn = history._connect(self.db)
            conn.close()
        self.assertEqual(history.recent(10, self.db)[0]["map_class"], "rc")

    def test_update_dan(self):
        history.record(sample(), self.db)
        self.assertTrue(history.update_dan("replay-1", "Reform 5 mid", self.db))
        self.assertEqual(history.get("replay-1", self.db)["dan"], "Reform 5 mid")
        self.assertFalse(history.update_dan("nope", "Reform 5 mid", self.db))

    def test_bad_payload_is_safe(self):
        self.assertFalse(history.record({}, self.db))
        self.assertFalse(history.record({"ok": True}, self.db))
        broken = sample()
        broken["replay"]["replayMd5"] = ""
        broken["replay"]["fileHash"] = ""
        self.assertFalse(history.record(broken, self.db))
        self.assertEqual(history.stats(self.db)["sessions"], 0)

    def test_stats(self):
        history.record(sample("a"), self.db)
        history.record(sample("b"), self.db)
        self.assertEqual(history.stats(self.db)["sessions"], 2)
        self.assertEqual(len(history.recent(1, self.db)), 1)


class SkillSpreadTest(unittest.TestCase):
    """段位谱这种"没有主导键型"的图：进综合 b50，但不进单键型 b10。"""

    @staticmethod
    def share(**kw):
        return [{"key": k, "label": v[0], "share": v[1]} for k, v in kw.items()]

    def test_dispersed_chart_gets_no_skill(self):
        # Malody 4K Extra Dan v3 [Extra-3] 的实测构成：Jack 31.7 / Stamina 24.0 / Speed 22.6 / Tech 21.7
        payload = {
            "patternShare": self.share(
                stack=("Jack", 31.7), cut=("Stamina", 24.0),
                spam=("Speed", 22.6), tech=("Tech", 21.7)),
            "msd": {"skillsets": {"stamina": 30.0, "technical": 29.4, "jackspeed": 28.8}},
        }
        skill, why = history.classify_skill(payload)
        self.assertIsNone(skill)
        self.assertIn("键型分散", why)

    def test_dominant_chart_keeps_skill(self):
        payload = {
            "patternShare": self.share(
                cut=("Stamina", 67.6), stack=("Jack", 16.0),
                tech=("Tech", 10.3), spam=("Speed", 3.8), ln=("LN", 2.3)),
        }
        skill, why = history.classify_skill(payload)
        self.assertEqual(skill, "stamina")
        self.assertIn("68%", why)

    def test_mid_spread_still_falls_back_to_msd(self):
        # 45%~55% 之间既没有压倒性键型、又不算分散，仍按 MSD 兜底
        payload = {
            "patternShare": self.share(tech=("Tech", 50.0), spam=("Speed", 50.0)),
            "msd": {"skillsets": {"technical": 30.0, "stream": 25.0}},
        }
        self.assertEqual(history.classify_skill(payload)[0], "tech")

    def test_migration_clears_dispersed_skills(self):
        db = tempfile.mktemp(suffix=".db")
        try:
            history.record(sample("a"), db)
            # 直接把历史写成"分散图但归了叠"的老状态，模拟旧规则留下的记录
            import json
            import sqlite3

            row = sample("a")
            row["patternShare"] = self.share(
                stack=("Jack", 31.7), cut=("Stamina", 24.0),
                spam=("Speed", 22.6), tech=("Tech", 21.7))
            history.record(row, db)
            con = sqlite3.connect(db)
            con.execute("UPDATE sessions SET skill='jack', pattern_label='Jack 占 32%'")
            con.execute("PRAGMA user_version = 4")
            con.commit()
            con.close()

            history.record(sample("b"), db)   # 随便写一局，触发 _connect 里的迁移
            con = sqlite3.connect(db)
            got = con.execute("SELECT skill FROM sessions WHERE key='a'").fetchone()[0]
            con.close()
            self.assertIsNone(got)
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(db + suffix)
                except OSError:
                    pass


class SameBeatmapTest(unittest.TestCase):
    """同图历史：报告里的走势图靠它，倍率不同必须分开。"""

    def setUp(self):
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.remove(self.db)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db + suffix)
            except OSError:
                pass

    def _write(self, key, date, acc, ur, rate=1.0, md5="bm-1", player=None):
        data = sample(key)
        data["replay"]["beatmapMd5"] = md5
        data["replay"]["rate"] = rate
        data["replay"]["date"] = date
        if player is not None:
            data["replay"]["player"] = player
        data["summary"]["accuracy"] = acc
        data["summary"]["ur"] = ur
        history.record(data, self.db)

    def test_returns_oldest_first(self):
        self._write("a", "2026-10-20 10:00", 95.0, 140)
        self._write("b", "2026-10-21 10:00", 96.5, 132)
        self._write("c", "2026-10-22 10:00", 97.2, 128)
        rows = history.same_beatmap("bm-1", path=self.db)
        self.assertEqual([r["acc"] for r in rows], [95.0, 96.5, 97.2])

    def test_other_beatmap_is_excluded(self):
        self._write("a", "2026-10-20 10:00", 95.0, 140, md5="bm-1")
        self._write("b", "2026-10-21 10:00", 90.0, 160, md5="bm-2")
        rows = history.same_beatmap("bm-1", path=self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["acc"], 95.0)

    def test_rate_filter_keeps_same_speed_only(self):
        self._write("a", "2026-10-20 10:00", 95.0, 140, rate=1.0)
        self._write("b", "2026-10-21 10:00", 92.0, 150, rate=1.2)
        rows = history.same_beatmap("bm-1", rate=1.0, path=self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["acc"], 95.0)

    def test_exclude_key_drops_the_same_replay(self):
        """同一份回放被再次导入时，不要把它算成「上一次」。

        走势图把历史行和本次连成线，同一局既在历史里、又是本次，就会出现两个点；
        如果再叠上判定口径的差异，看起来就是「同一局打出两个成绩」。
        """
        self._write("a", "2026-10-20 10:00", 95.0, 140)
        self._write("b", "2026-10-21 10:00", 96.5, 132)
        rows = history.same_beatmap("bm-1", path=self.db, exclude_key="b")
        self.assertEqual([r["acc"] for r in rows], [95.0])

    def test_exclude_key_of_unknown_replay_changes_nothing(self):
        self._write("a", "2026-10-20 10:00", 95.0, 140)
        rows = history.same_beatmap("bm-1", path=self.db, exclude_key="not-there")
        self.assertEqual(len(rows), 1)

    def test_empty_md5_returns_nothing(self):
        self.assertEqual(history.same_beatmap("", path=self.db), [])

    def test_other_player_excluded(self):
        # 别人的回放也会入库，不能拿来当「上次」的对照
        self._write("a", "2026-10-20 10:00", 95.0, 140, player="me")
        self._write("b", "2026-10-21 10:00", 99.9, 70, player="someone")
        rows = history.same_beatmap("bm-1", path=self.db, owner="me")
        self.assertEqual([r["acc"] for r in rows], [95.0])

    def test_nameless_rows_kept(self):
        # 回放里没写名字的旧记录判断不了，留着（真要挡的是写了别人名字的）
        self._write("a", "2026-10-20 10:00", 95.0, 140)
        self._write("b", "2026-10-21 10:00", 99.9, 70, player="someone")
        rows = history.same_beatmap("bm-1", path=self.db, owner="me")
        self.assertEqual([r["acc"] for r in rows], [95.0])

    def test_no_owner_means_no_filter(self):
        # 没配置玩家名时过滤只会瞎猜，退回全部
        self._write("a", "2026-10-20 10:00", 95.0, 140, player="me")
        self._write("b", "2026-10-21 10:00", 99.9, 70, player="someone")
        rows = history.same_beatmap("bm-1", path=self.db, owner="")
        self.assertEqual(len(rows), 2)

    def test_only_me_can_be_disabled(self):
        self._write("a", "2026-10-20 10:00", 95.0, 140, player="me")
        self._write("b", "2026-10-21 10:00", 99.9, 70, player="someone")
        rows = history.same_beatmap("bm-1", path=self.db, owner="me", only_me=False)
        self.assertEqual(len(rows), 2)

    def test_limit_keeps_most_recent(self):
        for i in range(5):
            self._write("k%d" % i, "2026-10-2%d 10:00" % i, 90.0 + i, 150)
        rows = history.same_beatmap("bm-1", limit=3, path=self.db)
        self.assertEqual([r["acc"] for r in rows], [92.0, 93.0, 94.0])


if __name__ == "__main__":
    unittest.main()
