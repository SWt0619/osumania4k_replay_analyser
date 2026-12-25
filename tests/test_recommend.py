"""相似谱面推荐：段位表、索引读不到要静默、同图集去重、门槛、按相似度排序。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import recommend  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def row(bid, sid, artist, title, version, dan, msd, *, cut=0.0, stack=1.0, spam=0.0,
        tech=0.0, ln=0.0, ln_ratio=0.0, bpm=180.0, nps=5.0, peak=8.0, year=2023):
    dims = [msd * 0.5] * 7
    return [bid, sid, artist, title, version, dan, msd, ln_ratio, bpm, nps, peak, year,
            cut, stack, spam, tech, ln] + dims


class RankTableTest(unittest.TestCase):
    """段位顺序表：段位是推荐的主轴，认错标签就等于推错图。"""

    def test_table_loaded(self):
        self.assertGreater(len(recommend._rank_table()), 100)

    def test_rank_increases_with_difficulty(self):
        intro = recommend.rank_of("Intro 1 low")
        reform = recommend.rank_of("Reform 6 mid")
        alpha = recommend.rank_of("Alpha low")
        self.assertIsNotNone(intro)
        self.assertIsNotNone(reform)
        self.assertIsNotNone(alpha)
        self.assertLess(intro, reform)
        self.assertLess(reform, alpha)

    def test_sublevel_order(self):
        # 同一段位内部：low < mid/low < mid < mid/high < high
        labels = ["Reform 6 low", "Reform 6 mid/low", "Reform 6 mid",
                  "Reform 6 mid/high", "Reform 6 high"]
        ranks = [recommend.rank_of(x) for x in labels]
        self.assertEqual(ranks, sorted(ranks))

    def test_out_of_range_labels(self):
        # estDiff2 在表两端会给 "< …" / "> …"，按相邻档处理，不能当成"认不出"
        self.assertEqual(recommend.rank_of("< Intro 1 low"), -1.0)
        last = recommend.rank_of("CloverWisp Theta high")
        self.assertEqual(recommend.rank_of("> CloverWisp Theta high"), last + 1.0)

    def test_ln_suffix_is_ignored(self):
        # 带 LN 段位的标签形如 "Reform 6 mid || Intro 2 low"，难度轴取 RC 那半
        self.assertEqual(recommend.rank_of("Reform 6 mid || Intro 2 low"),
                         recommend.rank_of("Reform 6 mid"))

    def test_unknown_labels(self):
        for label in ("", None, "Unknown difficulty", "5 段", "Reform 99 mid"):
            self.assertIsNone(recommend.rank_of(label), label)


class RecommendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_rec_")
        self.path = os.path.join(self.tmp, "similar_index.json")
        self.rows = [
            row(1, 101, "A", "Song One", "Insane", "Reform 6 mid", 20.0),
            row(2, 102, "B", "Song Two", "Hard", "Reform 6 mid/low", 20.5, cut=0.1, stack=0.9),
            row(3, 103, "C", "Song Three", "Another", "Reform 7 low", 22.0, tech=0.4, stack=0.6),
            row(4, 104, "D", "Song Four", "Easy", "Intro 2 mid", 8.0),
            row(5, 105, "E", "Song Five", "Lunatic", "Reform 6 high", 20.2, ln=0.9, ln_ratio=0.6),
            row(6, 106, "F", "Song Six", "Expert", "Reform 6 mid", 20.1, cut=0.15, stack=0.85),
            row(7, 107, "G", "Song Seven", "Hyper", "Reform 5 mid/high", 19.0, cut=0.2, stack=0.8),
            row(8, 108, "H", "Song Eight", "Extra", "Reform 6 high", 20.4, cut=0.05, stack=0.95),
        ]
        self._write(self.rows)
        self.patches = [mock.patch.object(recommend, "index_path", return_value=self.path)]
        for p in self.patches:
            p.start()
        recommend._INDEX = None

    def tearDown(self):
        for p in self.patches:
            p.stop()
        recommend._INDEX = None

    def _write(self, rows):
        payload = {"version": 1, "minYear": 2020, "cats": list(recommend.CATS),
                   "rows": rows}
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def test_returns_sorted_by_score(self):
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0}, ln_ratio=0.0)
        self.assertTrue(out)
        sims = [x["similarity"] for x in out]
        self.assertEqual(sims, sorted(sims, reverse=True))
        self.assertEqual(out[0]["bid"], 1)
        self.assertEqual(out[0]["danGap"], 0)
        for item in out:
            self.assertEqual(item["downloadUrl"],
                             "https://dl.sayobot.cn/beatmaps/download/novideo/%d" % item["sid"])
            self.assertTrue(item["pageUrl"].startswith("https://osu.ppy.sh/beatmapsets/"))

    def test_for_session_labels_are_chinese(self):
        payload = {"beatmap": {"notes": 1000, "holds": 0, "artist": "", "title": ""},
                   "patternShare": [{"key": "stack", "share": 100.0}]}
        out = recommend.for_session(payload, "Reform 6 mid")
        self.assertTrue(out)
        for item in out:
            self.assertIn(item["label"], ("Stream", "Jack", "Speed", "Tech", "LN"))
            self.assertTrue(item["shareLabel"])
            self.assertIn("Jack", item["shareLabel"])

    def test_default_limit_is_five(self):
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 0.95, "cut": 0.05})
        self.assertEqual(len(out), 5)          # 候选够，就给满五张
        self.assertNotIn(4, [x["bid"] for x in out])   # 段位差太大的不进
        self.assertNotIn(5, [x["bid"] for x in out])   # 长条图不进 RC 的推荐

    def test_limit_can_be_lowered(self):
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0}, limit=2)
        self.assertEqual(len(out), 2)

    def test_dan_gate_keeps_easy_map_out(self):
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0})
        self.assertNotIn(4, [x["bid"] for x in out])

    def test_near_dan_passes_gate(self):
        # Reform 5 mid/high 比 Reform 6 mid 低 4 档，正好在门槛上，不该被段位门槛刷掉
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 0.8, "cut": 0.2})
        self.assertIn(7, [x["bid"] for x in out])

    def test_same_map_excluded_even_with_messy_title(self):
        """作者/曲名的大小写、空格、符号差异不能让它推荐到自己。

        镜像站的元数据与 .osu 里写的经常差一点（"A & B" vs "A, B"、多个空格、
        全角空格），以前用字符串直接相等比较，这类图会把自己以 100% 相似度推上来。
        """
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  artist="A  ", title="SONG ONE", version="insane")
        self.assertNotIn(1, [x["bid"] for x in out])
        # 作者写法不同，但曲名 + 难度名一致，同样要排除
        out2 = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                   artist="Someone Else", title="Song-One", version="Insane")
        self.assertNotIn(1, [x["bid"] for x in out2])

    def test_same_map_excluded_by_beatmap_id_when_titles_differ(self):
        """`.osu` 里的曲名与索引里的对不上时，仍要能靠 bid 排掉自己。

        真实案例（uynet - Mach space journey）：`.osu` 里 Title/TitleUnicode 是
        "音速宇宙旅行"，而镜像站索引里记的是 "Mach space journey"，两边归一化后
        仍然不同，只按名字判断就会把自己以 100% 相似度推上来。
        """
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  artist="A", title="音速宇宙旅行",
                                  exclude_bid=1)
        self.assertNotIn(1, [x["bid"] for x in out])

    def test_title_alt_matches_without_beatmap_id(self):
        """`.osu` 里没有 BeatmapID 时，Title 与 TitleUnicode 两种写法都要参与比对。"""
        # 主标题认不出（索引里是 Song One），备用标题能对上 → 排除
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  artist="A", title="音速宇宙旅行",
                                  title_alt="Song One")
        self.assertNotIn(1, [x["bid"] for x in out])
        # 反过来：主标题能对上，备用标题是另一种写法，同样排除
        out2 = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                   artist="A", title="Song One",
                                   title_alt="音速宇宙旅行", version="Insane")
        self.assertNotIn(1, [x["bid"] for x in out2])

    def test_exclude_bid_does_not_drop_neighbours(self):
        """按 bid 排除只能排掉那一条，别人的推荐照常给。"""
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  exclude_bid=1)
        self.assertTrue(out)
        self.assertNotIn(1, [x["bid"] for x in out])

    def test_bpm_gap_breaks_the_tie(self):
        """dan 与键型都一样时，BPM 更接近的应该排前面。

        真实案例：一批谱面是同一首曲子的倍速版（1.1x / x0.796…），dan 能完全对上，
        但 BPM 差一大截，打起来完全是两回事。
        """
        self._write([
            row(101, 201, "A", "Far BPM", "v", "Reform 6 mid", 20.0, bpm=140.0),
            row(102, 202, "B", "Near BPM", "v", "Reform 6 mid", 20.0, bpm=215.0),
        ])
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0}, bpm=220.0)
        self.assertEqual([x["bid"] for x in out][0], 102)
        self.assertLess(abs(out[0]["bpmGap"]), abs(out[1]["bpmGap"]))

    def test_missing_bpm_falls_back_to_two_terms(self):
        # 不知道本局 BPM 时不应崩，也不该把 bpmGap 写成 0
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0})
        self.assertTrue(out)
        self.assertIsNone(out[0]["bpmGap"])

    def test_same_song_is_excluded(self):
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  artist="A", title="Song One")
        self.assertNotIn(1, [x["bid"] for x in out])

    def test_same_set_is_deduped(self):
        self._write(self.rows + [row(9, 101, "A", "Song One", "Extra", "Reform 6 mid", 20.1)])
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0},
                                  artist="Z", title="Other")
        sids = [x["sid"] for x in out]
        self.assertEqual(len(sids), len(set(sids)))
        self.assertNotIn(9, [x["bid"] for x in out])   # 同图集只留最像的一个难度

    def test_unparsable_dan_row_is_skipped(self):
        self._write(self.rows + [row(10, 110, "I", "Song Ten", "Insane", "Unknown", 20.0)])
        out = recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0})
        self.assertNotIn(10, [x["bid"] for x in out])

    def test_ln_gate_excludes_long_note_maps(self):
        out = recommend.recommend(dan="Reform 6 high", share={"stack": 1.0}, ln_ratio=0.0)
        self.assertNotIn(5, [x["bid"] for x in out])

    def test_ln_query_keeps_ln_maps(self):
        out = recommend.recommend(dan="Reform 6 high", share={"ln": 0.9}, ln_ratio=0.6)
        self.assertEqual([x["bid"] for x in out], [5])

    def test_low_pattern_similarity_returns_fewer(self):
        # 查询键型是"乱"，索引里没有像的：宁可不推，也不硬凑五张
        out = recommend.recommend(dan="Reform 6 mid", share={"spam": 1.0})
        self.assertLessEqual(len(out), 1)

    def test_missing_index_returns_empty(self):
        os.remove(self.path)
        recommend._INDEX = None
        self.assertEqual(recommend.recommend(dan="Reform 6 mid", share={"stack": 1.0}), [])
        self.assertFalse(recommend.available())

    def test_no_dan_returns_empty(self):
        for dan in (None, "", "Unknown"):
            self.assertEqual(recommend.recommend(dan=dan, share={"stack": 1.0}), [])

    def test_for_session_reads_shares_and_dan(self):
        captured = {}

        def fake(dan, share, ln_ratio=0.0, artist="", title="", version="",
                 artist_alt="", title_alt="", exclude_bid=None,
                 exclude_sid=None, limit=5, bpm=0.0):
            captured.update(dan=dan, share=share, ln_ratio=ln_ratio,
                            artist=artist, title=title, version=version,
                            artist_alt=artist_alt, title_alt=title_alt,
                            exclude_bid=exclude_bid, exclude_sid=exclude_sid,
                            limit=limit, bpm=bpm)
            return []

        payload = {
            "beatmap": {"notes": 1000, "holds": 250, "artist": "X", "title": "Y",
                        "difficulty": "Insane"},
            "patternShare": [{"key": "stack", "share": 62.0}, {"key": "cut", "share": 30.0}],
        }
        with mock.patch.object(recommend, "recommend", side_effect=fake):
            recommend.for_session(payload, "Reform 6 mid")
        self.assertEqual(captured["dan"], "Reform 6 mid")
        self.assertEqual(captured["ln_ratio"], 0.25)
        self.assertAlmostEqual(captured["share"]["stack"], 0.62)
        self.assertEqual(captured["artist"], "X")
        self.assertEqual(captured["version"], "Insane")
        self.assertEqual(captured["limit"], 5)

    def test_for_session_passes_ids_and_unicode_names(self):
        """把自己排掉要靠 bid/sid + 两种曲名写法，这些都得从分析与结果里带出来。"""
        captured = {}

        def fake(**kw):
            captured.update(kw)
            return []

        payload = {
            "beatmap": {"notes": 1000, "holds": 0, "artist": "uynet", "title": "音速宇宙旅行",
                        "titleAlt": "Mach space journey", "artistAlt": "uynet",
                        "difficulty": "Another", "beatmapId": 4191779, "beatmapSetId": 2013835},
            "patternShare": [{"key": "speed", "share": 100.0}],
        }
        with mock.patch.object(recommend, "recommend", side_effect=fake):
            recommend.for_session(payload, "Reform 6 mid")
        self.assertEqual(captured["exclude_bid"], 4191779)
        self.assertEqual(captured["exclude_sid"], 2013835)
        self.assertEqual(captured["title_alt"], "Mach space journey")
        self.assertEqual(captured["title"], "音速宇宙旅行")

    def test_for_session_without_ids_still_works(self):
        """老的 `.osu` 可能没写 BeatmapID，此时不能把 exclude_bid 传成 0（会误排 bid=0）。"""
        captured = {}

        def fake(**kw):
            captured.update(kw)
            return []

        payload = {"beatmap": {"notes": 100, "holds": 0, "title": "T"},
                   "patternShare": []}
        with mock.patch.object(recommend, "recommend", side_effect=fake):
            recommend.for_session(payload, "Reform 6 mid")
        self.assertIsNone(captured["exclude_bid"])
        self.assertIsNone(captured["exclude_sid"])


class RealIndexTest(unittest.TestCase):
    """仓库里带了 data/similar_index.json 时，真实的图要能推得出来。"""

    def setUp(self):
        recommend._INDEX = None

    def tearDown(self):
        recommend._INDEX = None

    def _first_row(self):
        path = os.path.join(ROOT, "data", "similar_index.json")
        if not os.path.isfile(path):
            self.skipTest("没有 similar_index.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("rows") or []
        if not rows:
            self.skipTest("索引是空的")
        return rows[0]

    def test_index_is_usable(self):
        self.assertTrue(recommend.available())

    def test_query_by_existing_row_finds_neighbours(self):
        r = self._first_row()
        share = {c: float(r[12 + i]) for i, c in enumerate(recommend.CATS)}
        out = recommend.recommend(dan=r[5], share=share, ln_ratio=float(r[7]))
        self.assertTrue(out)
        self.assertEqual(len(out), 5)
        self.assertEqual(out[0]["bid"], r[0])        # 和自己最像
        self.assertEqual(out[0]["danGap"], 0)
        for item in out:
            self.assertIn("downloadUrl", item)
            self.assertIn("similarity", item)
            self.assertIn("danGap", item)
            self.assertGreaterEqual(item["danGap"], 0)

    def test_analysis_payload_can_be_queried(self):
        from app.core.analyze import analyze, set_msd_cache_path
        from tests.helpers import osr_bytes, osu_text, write

        objects = [(1000 + i * 120, i % 4, None) for i in range(400)]
        bm = write(osu_text(objects, keys=4), ".osu")
        rep = write(osr_bytes([(t, 1 << c) for t, c, _e in objects]), ".osr")
        set_msd_cache_path("")
        data = analyze(rep, beatmap_path=bm)
        items = recommend.for_session(data, "Reform 1 mid")
        self.assertIsInstance(items, list)
        for item in items:
            self.assertIn(item["label"], ("Stream", "Jack", "Speed", "Tech", "LN"))


class SameSongTest(unittest.TestCase):
    """图包类谱面：歌名写在难度名里，同一首歌的不同图包不能重复推荐。"""

    def test_core_song_from_pack_difficulty(self):
        self.assertEqual(recommend._core_songs("Blue Star feat. Hatsune Miku ([Crz]Rachel)"), {"bluestar"})
        self.assertEqual(recommend._core_songs("([Crz]Rachel) Blue Star"), {"bluestar"})
        self.assertIn("bluestar", recommend._core_songs("[Lv.2] [Crz]Rachel - Blue Star"))

    def test_normal_difficulty_names_are_not_song_names(self):
        for name in ("Insane", "Reform 9 mid/high", "Lv.14", "8dan"):
            self.assertEqual(recommend._core_songs(name), set(), name)
        # 纯作者名会留下 rachel，但不会与歌名相交，不构成误判
        self.assertEqual(recommend._core_songs("[Crz]Rachel"), {"rachel"})

    def test_same_song_rejects_other_pack(self):
        row = ["bid", "sid", "artist", "Flashnia's Pack", "([Crz]Rachel) Blue Star"]
        self.assertTrue(recommend._same_song("Blue Star feat. Hatsune Miku ([Crz]Rachel)", row))

    def test_different_song_is_kept(self):
        row = ["bid", "sid", "artist", "Cosmic Pack", "Cosmic Fantastic Lovesong (28-)"]
        self.assertFalse(recommend._same_song("Blue Star feat. Hatsune Miku ([Crz]Rachel)", row))

    def test_same_song_other_mapper_is_kept(self):
        """同曲不同谱师是合理的推荐，不能当成"自己"排掉。"""
        row = ["bid", "sid", "artist", "Another Pack", "Blue Star (Another Mapper)"]
        self.assertFalse(recommend._same_song("Blue Star feat. Hatsune Miku ([Crz]Rachel)", row))

    def test_same_song_without_author_tags_is_kept(self):
        row = ["bid", "sid", "artist", "Another Pack", "Blue Star"]
        self.assertFalse(recommend._same_song("Blue Star feat. Hatsune Miku ([Crz]Rachel)", row))


if __name__ == "__main__":
    unittest.main()
