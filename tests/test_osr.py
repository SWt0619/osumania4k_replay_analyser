"""回放解析：头字段、帧增量累加、截断抢救、lazer 附带的判定统计。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.osr import (  # noqa: E402
    LAZER_VERSION,
    MOD_DT,
    MOD_HD,
    MOD_HT,
    MOD_MR,
    MOD_NC,
    MOD_RANDOM,
    MOD_SCORE_V2,
    OsrError,
    RawFrame,
    Replay,
    decode_mods,
    detect_judge_mode,
    extract_events,
    judge_source,
    mods_human,
    parse_osr,
)
from tests.helpers import osr_bytes, write


class OsrParseTest(unittest.TestCase):
    def test_header_fields(self):
        data = osr_bytes([(1000, 1), (1300, 0)], beatmap_md5="a" * 32, player="人", score=123456,
                         max_combo=7, mods=MOD_HD | MOD_DT, counts=(10, 2, 1, 0, 0, 1))
        r = parse_osr(write(data, ".osr"))
        self.assertEqual(r.mode, 3)
        self.assertEqual(r.beatmap_md5, "a" * 32)
        self.assertEqual(r.player, "人")
        self.assertEqual(r.score, 123456)
        self.assertEqual(r.max_combo, 7)
        self.assertEqual(r.mod_names, ["HD", "DT"])
        self.assertEqual(r.header_judgements["great"], 10)
        self.assertEqual(r.header_judgements["miss"], 1)

    def test_frame_times_are_accumulated(self):
        r = parse_osr(write(osr_bytes([(500, 1), (900, 0), (1200, 4)]), ".osr"))
        self.assertEqual([f.time for f in r.frames], [500.0, 900.0, 1200.0])
        self.assertEqual([f.mask for f in r.frames], [1, 0, 4])

    def test_press_and_release_events(self):
        r = parse_osr(write(osr_bytes([(500, 1), (900, 0), (1200, 1), (1500, 1)]), ".osr"))
        presses, releases = extract_events(r.frames)
        self.assertEqual([(p.time, p.column) for p in presses], [(500.0, 0), (1200.0, 0)])
        self.assertEqual([(x.time, x.column) for x in releases], [(900.0, 0)])

    def test_multi_column_mask(self):
        r = parse_osr(write(osr_bytes([(500, 0b1011)]), ".osr"))
        presses, _ = extract_events(r.frames)
        self.assertEqual([p.column for p in presses], [0, 1, 3])

    def test_empty_file_raises(self):
        with self.assertRaises(OsrError):
            parse_osr(write(b"", ".osr"))

    def test_garbage_file_raises(self):
        with self.assertRaises(OsrError):
            parse_osr(write(b"\x03" + b"x" * 8, ".osr"))

    def test_header_tiers_map_to_mania_judgements(self):
        # 文件里的六元组顺序是 300 / 100 / 50 / MAX(geki) / 200(katu) / MISS，
        # 而内部口径是 MAX / 300 / 200 / 100 / 50 / MISS，换算时不能把 count100 当成 200
        data = osr_bytes([(1000, 1)], counts=(7, 3, 2, 1, 4, 5))
        r = parse_osr(write(data, ".osr"))
        h = r.header_judgements
        self.assertEqual(h["great"], 7)
        self.assertEqual(h["good"], 4)     # katu
        self.assertEqual(h["ok"], 3)       # count100
        self.assertEqual(h["meh"], 2)      # count50
        self.assertEqual(h["miss"], 5)

    def test_truncated_block_is_flagged(self):
        # 声明长度大于实际字节：解压可能仍成功，但必须标成残卷
        r = parse_osr(write(osr_bytes([(1000 + i * 100, 1) for i in range(80)], truncated=True), ".osr"))
        self.assertTrue(r.truncated)
        self.assertGreaterEqual(len(r.frames), 30)

    def test_score_info_counts_when_header_is_zero(self):
        info = {"Statistics": {"Perfect": 5, "Great": 3, "Miss": 1, "SmallTick": 9}}
        data = osr_bytes([(1000, 1)], version=30000001, counts=(0, 0, 0, 0, 0, 0),
                         online_id=42, score_info=info)
        r = parse_osr(write(data, ".osr"))
        self.assertEqual(r.online_id, 42)
        self.assertIsNotNone(r.score_info)
        counts = r.header_judgements
        self.assertEqual(counts["perfect"], 5)
        self.assertEqual(counts["great"], 3)
        self.assertEqual(counts["miss"], 1)


class ModsTest(unittest.TestCase):
    def test_decode_order_and_key_mods(self):
        self.assertEqual(decode_mods(0), [])
        self.assertIn("4K", decode_mods(1 << 16))
        self.assertIn("MR", decode_mods(MOD_MR))

    def test_random_mod_bit(self):
        self.assertEqual(MOD_RANDOM, 1 << 21)
        self.assertEqual(decode_mods(MOD_RANDOM), ["RD"])
        self.assertEqual(mods_human(MOD_RANDOM), "RD（列序随机）")
        self.assertEqual(decode_mods(MOD_RANDOM | MOD_MR), ["RD", "MR"])

    def test_human_text(self):
        self.assertEqual(mods_human(0), "无 Mod")
        self.assertIn("隐藏", mods_human(MOD_HD))


def _replay(mods: int = 0, score_info: dict | None = None, version: int = LAZER_VERSION) -> Replay:
    return Replay(
        path="x.osr", mode=3, version=version, beatmap_md5="0" * 32,
        player="p", replay_md5="1" * 32, count300=0, count100=0, count50=0,
        geki=0, katu=0, count_miss=0, score=0, max_combo=0, perfect=False,
        mods=mods, timestamp=None, score_info=score_info,
    )


class RateTest(unittest.TestCase):
    """速度倍率：lazer 能自己调，stable 只有 1.5 / 0.75 两档。

    这一项错了不会让判定失败，只会让 UR、段位估计、播放速度一起偏掉，
    所以单独立一组测试盯着。
    """

    @staticmethod
    def _mods(acronym: str, speed=None) -> dict:
        item = {"acronym": acronym}
        if speed is not None:
            item["settings"] = {"speed_change": speed}
        return {"mods": [item]}

    def test_lazer_custom_dt(self):
        rp = _replay(MOD_DT, self._mods("DT", 1.35))
        self.assertEqual(rp.custom_rate, 1.35)
        self.assertEqual(rp.rate, 1.35)

    def test_lazer_custom_ht_and_nightcore(self):
        self.assertEqual(_replay(MOD_HT, self._mods("HT", 0.8)).rate, 0.8)
        self.assertEqual(_replay(MOD_NC, self._mods("NC", 1.2)).rate, 1.2)
        # Daycore 走的是 HT 那条线，倍速同样可以自己调
        self.assertEqual(_replay(MOD_HT, self._mods("DC", 0.85)).rate, 0.85)

    def test_missing_setting_falls_back_to_legacy(self):
        self.assertEqual(_replay(MOD_DT, self._mods("DT")).rate, 1.5)
        self.assertEqual(_replay(MOD_HT, self._mods("HT")).rate, 0.75)

    def test_bad_value_falls_back_to_legacy(self):
        for bad in ("abc", None, 0, -1, {}):
            with self.subTest(bad=bad):
                self.assertEqual(_replay(MOD_DT, self._mods("DT", bad)).rate, 1.5)

    def test_other_mods_ignored(self):
        # HD 没有倍速设置，别把它的 settings 当倍速读
        rp = _replay(MOD_HD, {"mods": [{"acronym": "HD", "settings": {"speed_change": 1.8}}]})
        self.assertEqual(rp.custom_rate, 0.0)
        self.assertEqual(rp.rate, 1.0)

    def test_mods_human_follows_real_rate(self):
        self.assertEqual(mods_human(MOD_DT, 1.35), "DT（加速 1.35×）")
        self.assertEqual(mods_human(MOD_DT, 1.5), "DT（加速 1.5×）")
        self.assertEqual(mods_human(MOD_HT, 0.8), "HT（减速 0.8×）")
        self.assertEqual(mods_human(MOD_NC, 1.2), "NC（夜核 1.2×）")

    def test_stable_has_no_custom_rate(self):
        self.assertEqual(_replay(MOD_DT, None, version=20240513).rate, 1.5)
        self.assertEqual(_replay(MOD_NC, None, version=20240513).rate, 1.5)
        self.assertEqual(_replay(MOD_HT, None, version=20240513).rate, 0.75)
        self.assertEqual(_replay(0, None, version=20240513).rate, 1.0)


class JudgeModeDetectTest(unittest.TestCase):
    def test_stable_without_v2(self):
        self.assertEqual(detect_judge_mode(20240513, 0), "v1")
        self.assertEqual(judge_source(20240513, 0), "stable-v1")

    def test_stable_with_scorev2_mod(self):
        self.assertEqual(detect_judge_mode(20240513, MOD_SCORE_V2), "v2")
        self.assertEqual(judge_source(20240513, MOD_SCORE_V2), "stable-v2")

    def test_lazer_defaults_to_v2(self):
        self.assertEqual(detect_judge_mode(LAZER_VERSION, 0), "v2")
        self.assertEqual(judge_source(30000019, 0), "lazer")

    def test_lazer_with_classic_uses_classic(self):
        info = {"mods": [{"acronym": "CL"}]}
        self.assertEqual(detect_judge_mode(30000019, 0, info), "classic")
        self.assertEqual(judge_source(30000019, 0, info), "lazer-classic")

    def test_lazer_without_classic_stays_v2(self):
        self.assertEqual(detect_judge_mode(30000019, 0, {"mods": []}), "v2")
        self.assertEqual(detect_judge_mode(30000019, 0, {"mods": [{"acronym": "HT"}]}), "v2")

    def test_scorev2_mod_is_decoded(self):
        self.assertEqual(decode_mods(MOD_SCORE_V2), ["ScoreV2"])

    def test_negative_mask_does_not_hang(self):
        """损坏回放解出负掩码时，算术右移 -1 >> 1 仍是 -1，早先会在这里死循环。"""
        presses, releases = extract_events([RawFrame(time=1000.0, mask=-1)])
        # 低 20 位全亮 = 20 个按下事件，不能卡住、也不能一个都不出
        self.assertEqual(len(presses), 20)
        self.assertEqual(releases, [])


if __name__ == "__main__":
    unittest.main()
