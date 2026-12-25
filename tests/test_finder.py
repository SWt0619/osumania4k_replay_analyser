"""随机找图的筛选逻辑：不依赖真实索引，用几行假数据把边界钉住。"""

import unittest

from app.core import dan as dan_mod
from app.core import finder

FIELDS = ["bid", "sid", "artist", "title", "version", "dan", "msd", "lnRatio",
          "bpm", "nps", "peakNps", "year"] + ["share_" + c for c in finder.CATS] \
    + ["msd_stream", "msd_jumpstream", "msd_handstream", "msd_stamina",
       "msd_jackspeed", "msd_chordjack", "msd_technical"] \
    + ["creator", "star", "length", "notes", "danValue", "danLabel", "danMethod",
       "lnDanValue", "lnDanLabel"]


def row(bid, sid, dan_value, share, length=150.0, star=5.0, method="roxy",
        title=None, ln_dan=None):
    """按真实索引的列序拼一行。dan_value / ln_dan 是连续段位。"""
    values = {
        "bid": bid, "sid": sid, "artist": "Artist", "title": title or ("Song %d" % bid),
        "version": "4K", "dan": dan_mod.to_label(dan_value), "msd": 18.0,
        "lnRatio": share.get("ln", 0.0),
        "bpm": 180.0, "nps": 6.0, "peakNps": 12.0, "year": 2022,
        "creator": "Mapper", "star": star, "length": length, "notes": 800,
        "danValue": dan_value, "danLabel": dan_mod.to_label(dan_value), "danMethod": method,
        "lnDanValue": ln_dan,
        "lnDanLabel": dan_mod.ln_label(ln_dan) if ln_dan is not None else "",
    }
    for c in finder.CATS:
        values["share_" + c] = share.get(c, 0.0)
    for d in ("stream", "jumpstream", "handstream", "stamina", "jackspeed", "chordjack", "technical"):
        values["msd_" + d] = 10.0
    return [values[f] for f in FIELDS]


class FinderTest(unittest.TestCase):
    def setUp(self):
        self._old = (finder._INDEX, finder._COLS, finder.MIN_POOL_FACTOR)
        finder._COLS = {name: i for i, name in enumerate(FIELDS)}
        # 假索引只有几行，缩小"池子要多大才不降级"的门槛，否则每个用例都会触发放宽
        finder.MIN_POOL_FACTOR = 1

    def tearDown(self):
        finder._INDEX, finder._COLS, finder.MIN_POOL_FACTOR = self._old

    def load(self, rows):
        finder._INDEX = [(r, {c: float(r[finder._COLS["share_" + c]]) for c in finder.CATS}) for r in rows]

    def test_filters_dan_span_and_pattern(self):
        self.load([
            row(1, 11, 5.0, {"stack": 0.7}),
            row(2, 12, 5.0, {"tech": 0.7}),
            row(3, 13, 9.0, {"stack": 0.7}),      # 段位超出 ±1
        ])
        out = finder.pick("rc", 6.0, "stack", 1)
        self.assertEqual([it["bid"] for it in out["items"]], [1])
        self.assertFalse(out["relaxed"])
        self.assertEqual((out["used"]["danMin"], out["used"]["danMax"]), (5.0, 7.0))

    def test_dan_span_is_inclusive(self):
        self.load([row(1, 11, 5.0, {"stack": 0.7}), row(2, 12, 7.0, {"stack": 0.7}),
                   row(3, 13, 7.1, {"stack": 0.7})])
        out = finder.pick("rc", 6.0, None, 2)
        self.assertEqual(sorted(it["bid"] for it in out["items"]), [1, 2])

    def test_cards_sorted_by_dan(self):
        # 抽到的顺序是随机的，但给用户之前必须按段位排好
        self.load([
            row(1, 11, 6.8, {}), row(2, 12, 5.2, {}),
            row(3, 13, 6.0, {}), row(4, 14, 5.8, {}),
        ])
        out = finder.pick("rc", 6.0, None, 8)
        dans = [it["danValue"] for it in out["items"]]
        self.assertEqual(dans, sorted(dans))
        self.assertEqual(len(dans), 4)

    def test_ln_mode_uses_ln_dan_and_needs_ln_body(self):
        self.load([
            row(1, 11, 6.0, {"ln": 0.6}, ln_dan=7.0),    # 面条图，LN 7 段
            row(2, 12, 6.0, {"ln": 0.5}, ln_dan=9.5),    # LN 段位在区间外
            row(3, 13, 6.0, {"ln": 0.02}, ln_dan=7.0),   # 只沾了一点长条，不算面条
            row(4, 14, 6.0, {"ln": 0.4}, ln_dan=None),   # 没有 LN 段位
        ])
        out = finder.pick("ln", 7.0, None, 1)
        self.assertEqual([it["bid"] for it in out["items"]], [1])
        self.assertEqual(out["mode"], "ln")
        self.assertEqual((out["used"]["danMin"], out["used"]["danMax"]), (6.0, 8.0))

    def test_ln_card_shows_ln_dan(self):
        self.load([row(1, 11, 6.0, {"ln": 0.6}, ln_dan=7.0, method="sunny")])
        it = finder.pick("ln", 7.0, None, 8)["items"][0]
        self.assertEqual(it["dan"], "LN 7 mid")
        self.assertEqual(it["danShort"], "LN 7.0")
        self.assertEqual(it["danValue"], 7.0)
        # 面条图一律走 Sunny，卡片上不再重复标算法
        self.assertEqual(it["danMethod"], "Sunny")

    def test_single_cat_only(self):
        self.load([
            row(1, 11, 5.0, {"cut": 0.3, "tech": 0.3}),
            row(2, 12, 5.0, {"cut": 0.2, "tech": 0.2}),
        ])
        out = finder.pick("rc", 5.0, "cut", 1)
        self.assertEqual([it["bid"] for it in out["items"]], [1])

    def test_relaxes_when_span_is_empty(self):
        self.load([row(1, 11, 8.2, {"stack": 0.8})])   # 只有 +2.2 段那档才够得着
        out = finder.pick("rc", 10.0, "stack", 1)
        self.assertTrue(out["relaxed"])
        self.assertLess(out["used"]["danMin"], 9.0)
        self.assertGreater(out["used"]["danMax"], 11.0)
        self.assertEqual(len(out["items"]), 1)
        # 放宽后的区间要能被人读懂（标签由同一张档位表反查）
        self.assertTrue(out["used"]["danMinLabel"])
        self.assertTrue(out["used"]["danMaxLabel"])

    def test_one_card_per_set_and_exclude(self):
        self.load([
            row(1, 11, 5.5, {"stack": 0.7}),
            row(2, 11, 5.6, {"stack": 0.7}),   # 同图集，只能留一张
            row(3, 12, 5.7, {"stack": 0.7}),
        ])
        out = finder.pick("rc", 6.0, "stack", 8)
        sids = [it["sid"] for it in out["items"]]
        self.assertEqual(len(sids), len(set(sids)))
        self.assertEqual(len(sids), 2)

        out2 = finder.pick("rc", 6.0, "stack", 8, exclude=[11])
        self.assertNotIn(11, [it["sid"] for it in out2["items"]])

    def test_card_fields(self):
        self.load([row(1, 11, 10.6, {"ln": 0.62}, length=151.0, star=5.24, method="sunny")])
        it = finder.pick("rc", 11.0, None, 8)["items"][0]
        self.assertEqual(it["length"], "2:31")
        self.assertEqual(it["pattern"], "LN")
        self.assertEqual(it["patternShare"], 62)
        self.assertIn("/beatmaps/11/", it["cover"])
        self.assertIn("11", it["download"])
        self.assertEqual(it["star"], 5.24)
        self.assertEqual(it["danValue"], 10.6)
        self.assertEqual(it["dan"], "Alpha low")
        self.assertEqual(it["danShort"], "10.6 段")
        self.assertEqual(it["danMethod"], "Sunny")

    def test_rows_without_dan_and_tiny_charts_are_skipped(self):
        """没估出段位的图和 30 秒以内的碎片图在 _load 里就该被剔掉。"""
        import json
        import os
        import tempfile

        rows = [
            row(1, 11, 6.0, {"stack": 0.7}),
            row(2, 12, 6.0, {"stack": 0.7}, length=10.0),
            row(3, 13, None, {"stack": 0.7}),
            row(4, 14, 6.0, {"stack": 0.7}),
        ]
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump({"version": 1, "fields": FIELDS, "rows": rows}, tmp)
        tmp.close()
        old_path = finder.index_path
        finder.index_path = lambda: tmp.name
        finder._INDEX = None
        try:
            out = finder.pick("rc", 6.0, None, 8)
            self.assertEqual(sorted(it["bid"] for it in out["items"]), [1, 4])
        finally:
            finder.index_path = old_path
            finder._INDEX = None
            os.unlink(tmp.name)


class DanLabelTest(unittest.TestCase):
    """段位标签 ↔ 连续段位：混合估算链的结果要靠这套换算才能按段位筛选。"""

    def test_rc_label_to_value(self):
        cases = {
            "Reform 5 low": 4.6,
            "Reform 1 mid": 1.0,
            "Intro 3 high": -0.6,
            "Alpha mid": 11.0,
            "Emik Zeta mid/high": 16.2,
            "Reform 1 low || < LN 5 mid": 0.6,   # 面图后缀要被切掉
            "< Intro 1 low": -4.4,
            "> CloverWisp Theta high": 18.4,
        }
        for label, want in cases.items():
            self.assertAlmostEqual(dan_mod.from_label(label), want, places=2, msg=label)

    def test_ln_label_to_value(self):
        cases = {
            "< LN 5 mid": 4.9,
            "LN 6 mid": 6.0,
            "LN 7 low": 6.6,
            "LN 10 high": 10.4,
            "Hypersovae LN 16 mid": 16.0,
            "Lnlism LN 17 mid/high": 17.2,
            "> Lnlism LN 17 high": 17.4,
        }
        for label, want in cases.items():
            self.assertAlmostEqual(dan_mod.from_ln_label(label), want, places=2, msg=label)

    def test_unknown_and_empty(self):
        for bad in ("", None, "Unknown RC difficulty", "Unknown LN", "随便写的"):
            self.assertIsNone(dan_mod.from_label(bad), bad)
            self.assertIsNone(dan_mod.from_ln_label(bad), bad)
        # RC 的标签不能被当成面条段位
        self.assertIsNone(dan_mod.from_ln_label("Reform 5 low"))

    def test_value_to_label_round_trip(self):
        for label in ("Reform 5 low", "Reform 10 high", "Alpha mid", "Intro 2 low"):
            self.assertEqual(dan_mod.to_label(dan_mod.from_label(label)), label)
        self.assertEqual(dan_mod.short_label(4.6), "4.6 段")
        # 0 段以下说"负几段"是错的，那里是 INTRO 1~3
        self.assertEqual(dan_mod.short_label(-3.4), "Intro 1")
        self.assertEqual(dan_mod.short_label(-2.0), "Intro 2")
        self.assertEqual(dan_mod.short_label(-1.0), "Intro 3")
        self.assertEqual(dan_mod.ln_label(7.0), "LN 7 mid")
        self.assertEqual(dan_mod.ln_label(4.9), "不到 LN 5")
        self.assertEqual(dan_mod.ln_label(16.4), "Hypersovae LN 16 high")


if __name__ == "__main__":
    unittest.main()
