"""Random mod：列序被打乱后，靠按键与音符的吻合度反推回来。

.osr 里不存重排结果，所以这里既验证"能推对"，也验证"推不准时不会硬改"。
"""

from __future__ import annotations

import itertools
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.analyze import analyze, set_msd_cache_path  # noqa: E402
from app.core.beatmap import parse_osu_text  # noqa: E402
from app.core.match import infer_random_order  # noqa: E402
from app.core.osr import MOD_MR, MOD_RANDOM  # noqa: E402
from tests.helpers import osr_bytes, osu_text, write  # noqa: E402


def distinct_map(n=320, step=125.0):
    """常规 4K 连打：每行一个音、四列轮转，每列自己间隔 500ms。

    打乱后，错误列序上的按键会整体偏移 125ms（MEH 档，权重 1/6），
    正确列序则是 0ms 偏移（MAX），所以"哪套列序对"是分得出来的。
    """
    objects = [(1000.0 + i * step, i % 4, None) for i in range(n)]
    return objects, [(t, 1 << c) for t, c, _e in objects]


def permute_frames(frames, perm):
    """把按键的列号按 perm 重排（谱面列 c → 回放列 perm[c]）。"""
    out = []
    for t, mask in frames:
        new = 0
        for c in range(4):
            if mask & (1 << c):
                new |= 1 << perm[c]
        out.append((t, new))
    return out


def run(objects, frames, mods=0):
    bm_path = write(osu_text(objects, keys=4), ".osu")
    rep_path = write(osr_bytes(frames, mods=mods), ".osr")
    set_msd_cache_path("")
    return analyze(rep_path, beatmap_path=bm_path)


class RandomOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.objects, cls.frames = distinct_map()
        cls.base = run(cls.objects, cls.frames, mods=0)

    def test_baseline_is_clean(self):
        self.assertEqual(self.base["summary"]["accuracy"], 100.0)
        self.assertFalse(any("Random" in w for w in self.base["warnings"]))
        self.assertIsNone(self.base["replay"]["columnOrder"])

    def test_every_permutation_recovers_accuracy(self):
        # 24 种重排全试一遍：推断后应当每一种都能还原成"没打乱"的结果
        for perm in itertools.permutations(range(4)):
            with self.subTest(perm=perm):
                data = run(self.objects, permute_frames(self.frames, perm), mods=MOD_RANDOM)
                self.assertAlmostEqual(data["summary"]["accuracy"], 100.0, delta=0.02)
                self.assertEqual(data["summary"]["counts"], self.base["summary"]["counts"])
                self.assertTrue(any("Random" in w for w in data["warnings"]))
                self.assertIn("RD", data["replay"]["modsList"])

    def test_inference_reports_order_and_margin(self):
        perm = (2, 0, 3, 1)
        bm = parse_osu_text(osu_text(self.objects, keys=4))
        from app.core.osr import extract_events, parse_osr

        rep = parse_osr(write(osr_bytes(permute_frames(self.frames, perm), mods=MOD_RANDOM), ".osr"))
        presses, releases = extract_events(rep.frames)
        order, best, second = infer_random_order(bm, presses, releases)
        self.assertEqual(order, list(perm))
        self.assertGreater(best, 0.95)
        # 其它列序会有一半的列错到相邻列上（MEH 档），分数明显更低
        self.assertGreater(best - second, 0.3)

    def test_warning_names_the_mapping(self):
        perm = (1, 3, 0, 2)
        data = run(self.objects, permute_frames(self.frames, perm), mods=MOD_RANDOM)
        self.assertEqual(data["replay"]["columnOrder"], list(perm))
        text = " ".join(data["warnings"])
        self.assertIn("Random", text)
        self.assertIn("0→1", text)
        self.assertIn("3→2", text)
        # 列号已经翻回谱面坐标系，不该再触发"回放里出现第 N 列"的配错提示
        self.assertNotIn("可能配错了谱面", text)

    def test_random_plus_mirror(self):
        # 两种 mod 叠起来仍然是一个列序，推断应该一起吃掉，不能只翻一半
        perm = (0, 3, 1, 2)
        mirrored = [(t, int(format(mask, "04b")[::-1], 2) if mask else 0)
                    for t, mask in permute_frames(self.frames, perm)]
        data = run(self.objects, mirrored, mods=MOD_RANDOM | MOD_MR)
        self.assertAlmostEqual(data["summary"]["accuracy"], 100.0, delta=0.02)
        self.assertEqual(data["summary"]["counts"], self.base["summary"]["counts"])


class HoldsWithRandomTest(unittest.TestCase):
    """长条也有"哪一列"的问题：按下和松手都要跟着重排。"""

    def test_holds_are_mapped_too(self):
        from tests.helpers import synth_case

        objects, frames = synth_case(seed=31, n=240, step=120, holds_every=7)
        self.assertTrue(any(obj[2] is not None for obj in objects))
        bm_path = write(osu_text(objects, keys=4), ".osu")
        base = analyze(write(osr_bytes(frames), ".osr"), beatmap_path=bm_path)

        perm = (3, 1, 0, 2)
        shuffled = run(objects, permute_frames(frames, perm), mods=MOD_RANDOM)
        self.assertAlmostEqual(shuffled["summary"]["accuracy"],
                               base["summary"]["accuracy"], delta=0.02)
        self.assertEqual(shuffled["summary"]["counts"], base["summary"]["counts"])
        self.assertEqual(shuffled["summary"]["comboBreaks"], base["summary"]["comboBreaks"])


class AmbiguousMapTest(unittest.TestCase):
    """四列完全对称的图（每行都是四押）分不出列序：不能硬改，也不能崩。"""

    def test_uniform_chords_stay_stable(self):
        objects = []
        t = 1000.0
        for _ in range(80):
            for c in range(4):
                objects.append((t, c, None))
            t += 150
        objects.sort()
        # 每行按下四键再松开：帧只在状态变化时才有意义，一直按住不会产生新的按键
        frames = []
        for tt, _c, _e in objects:
            frames.append((tt, 0b1111))
            frames.append((tt + 10, 0))
        base = run(objects, frames, mods=0)
        data = run(objects, frames, mods=MOD_RANDOM)
        self.assertEqual(base["summary"]["accuracy"], 100.0)
        self.assertAlmostEqual(data["summary"]["accuracy"], 100.0, delta=0.02)
        # 同分时保留原序列，所以列序就是 0,1,2,3
        self.assertIn("0→0", " ".join(data["warnings"]))

    def test_inference_on_empty_map(self):
        bm = parse_osu_text(osu_text([], keys=4))
        order, best, second = infer_random_order(bm, [], [])
        self.assertEqual(order, [0, 1, 2, 3])
        self.assertEqual((best, second), (0.0, 0.0))

    def test_inference_without_presses_does_not_crash(self):
        bm = parse_osu_text(osu_text([(1000 + i * 120, i % 4, None) for i in range(40)], keys=4))
        order, best, second = infer_random_order(bm, [], [])
        self.assertEqual(order, [0, 1, 2, 3])
        self.assertEqual(best, 0.0)


if __name__ == "__main__":
    unittest.main()
