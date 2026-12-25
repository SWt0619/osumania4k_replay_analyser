"""键型判定：分类优先级、叠的判据、分块覆盖。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.beatmap import parse_osu_text  # noqa: E402
from app.core.patterns import (  # noqa: E402
    Block,
    NoteContext,
    _block_category,
    _rhythm_repeat,
    _snap_bucket,
    assign_coarse,
    assign_subpattern,
    build_blocks,
    build_context,
    classify,
    dominant_class,
    difficulty_weight,
    is_jack_gap,
    pattern_label,
    signature,
    signature_edges,
)
from tests.helpers import osu_text  # noqa: E402


def ctx(**kw):
    base = dict(index=0, time=1000.0, column=0, density_1s=4.0, density_local=1,
                chord_size=1, column_load=1, beat_length=500.0, subdivision=0.5,
                is_stream=False, is_trill=False, is_anchor=False, is_jack=False)
    base.update(kw)
    return NoteContext(**base)


class ClassifyTest(unittest.TestCase):
    def test_none_context(self):
        self.assertEqual(classify(None), "single")
        self.assertEqual(pattern_label(ctx()), "Single")

    def test_ln_block_is_not_split_into_rc_patterns(self):
        self.assertEqual(classify(ctx(coarse="ln", chord_size=4)), "longnote")

    def test_calm_block_uses_chord_size(self):
        self.assertEqual(classify(ctx(coarse="calm", chord_size=4)), "quad")
        self.assertEqual(classify(ctx(coarse="calm", chord_size=3)), "hand")
        self.assertEqual(classify(ctx(coarse="calm", chord_size=2)), "jump")
        self.assertEqual(classify(ctx(coarse="calm", chord_size=1)), "single")

    def test_stack_prefers_chordjack(self):
        c = ctx(coarse="stack", chord_size=2, is_jack=True)
        self.assertEqual(classify(c), "chordjack")
        self.assertEqual(classify(ctx(coarse="stack", chord_size=2, repeat_chord=True)), "chordjack")

    def test_stack_single_is_minijack_not_single(self):
        self.assertEqual(classify(ctx(coarse="stack", is_jack=True, jack_run_len=2)), "minijack")
        self.assertEqual(classify(ctx(coarse="stack", is_jack=True, jack_run_len=3)), "longjack")
        self.assertEqual(classify(ctx(coarse="stack")), "minijack")
        self.assertEqual(classify(ctx(coarse="stack", column_dominant=True)), "anchor")

    def test_cut_uses_chord_mix(self):
        self.assertEqual(classify(ctx(coarse="cut", chord_mix=(0.0, 0.0, 0.0))), "stream")
        self.assertEqual(classify(ctx(coarse="cut", chord_mix=(1.0, 0.0, 0.0))), "jumpstream")
        self.assertEqual(classify(ctx(coarse="cut", chord_mix=(0.4, 0.4, 0.0))), "handstream")
        # 4K 里没有 quadstream：四押就是四键全按，出现的地方按 handstream 归
        # （真正成段的四押在块级别已经判成"叠"了）
        self.assertEqual(classify(ctx(coarse="cut", chord_mix=(0.3, 0.3, 0.1))), "handstream")
        self.assertEqual(
            classify(ctx(coarse="cut", chord_mix=(0.3, 0.3, 0.1), keys=7)), "quadstream")
        self.assertEqual(classify(ctx(coarse="cut", chord_size=2, is_trill=True)), "jumptrill")

    def test_spam_block(self):
        self.assertEqual(classify(ctx(coarse="spam", is_trill=True)), "trill")
        # 乱块里的连打叫「高速连打」，不叫「单押切」——大类是乱，细分不能写切
        self.assertEqual(classify(ctx(coarse="spam", is_stream=True)), "spamstream")
        self.assertEqual(classify(ctx(coarse="spam", chord_size=2)), "jump")

    def test_tech_block(self):
        self.assertEqual(classify(ctx(coarse="tech", is_trill=True)), "trill")
        self.assertEqual(classify(ctx(coarse="tech", is_trill=True, chord_size=2)), "jumptrill")
        self.assertEqual(classify(ctx(coarse="tech", is_jack=True, chord_size=3)), "chordjack")
        self.assertEqual(classify(ctx(coarse="tech", is_stream=True, chord_mix=(0.5, 0, 0))), "jumpstream")

    def test_unassigned_block_falls_back_to_motion(self):
        self.assertEqual(classify(ctx(is_jack=True)), "minijack")
        self.assertEqual(classify(ctx(is_jack=True, chord_size=2)), "chordjack")
        self.assertEqual(classify(ctx(is_stream=True)), "stream")
        self.assertEqual(classify(ctx(chord_size=4)), "quad")
        self.assertEqual(classify(ctx(chord_size=3)), "hand")
        self.assertEqual(classify(ctx(chord_size=2)), "jump")


class RhythmChangeTest(unittest.TestCase):
    """「技术」靠节奏在变来认，不能靠密度或"混了几种细分"的静态构成。"""

    def _seg(self, gaps):
        t = 1000.0
        out = [ctx(index=0, time=t)]
        for i, g in enumerate(gaps):
            t += g
            out.append(ctx(index=i + 1, time=t))
        return out

    def test_uniform_stream_is_predictable(self):
        self.assertAlmostEqual(_rhythm_repeat(self._seg([55.0] * 40)), 1.0, places=3)

    def test_fixed_figure_repeats(self):
        # 16 分 + 8 分 的固定图样（55,55,110 循环）：节奏是"有型"的，可预测
        seg = self._seg([55.0, 55.0, 110.0] * 14)
        self.assertGreater(_rhythm_repeat(seg), 0.95)

    def test_changing_rhythm_is_not_predictable(self):
        # 12 分、16 分、24 分掺着来：找不到短周期
        seg = self._seg([55.0, 73.0, 55.0, 37.0, 110.0, 55.0, 73.0, 55.0,
                         37.0, 55.0, 73.0, 110.0, 55.0, 37.0, 55.0, 73.0,
                         55.0, 110.0, 37.0, 55.0, 73.0, 55.0, 37.0, 110.0])
        self.assertLess(_rhythm_repeat(seg), 0.5)

    def test_fast_and_uniform_is_speed_not_tech(self):
        # 同样很密：节奏不变 → 乱；节奏在变 → 技术
        common = dict(hold_ratio=0.0, calm_share=0.0, snap_ent=0.0, jack=0.0,
                      same_group=0.0, regularity=1.0, chord=0.05, quad=0.0, fast=0.95)
        self.assertEqual(_block_category(repeat=1.0, **common), "spam")
        self.assertEqual(_block_category(repeat=0.45, **common), "tech")

    def test_same_group_only_counts_on_eighth_layer(self):
        """和弦组重复只在 1/8 层算叠。

        16 分行的双押切图写出来就是 12-34-12-34，和弦组天然重复，但那是切。
        Exile 的 16 分同轨只占 1%，却因为 same_group 0.65 被整段判成叠。
        """
        common = dict(hold_ratio=0.0, calm_share=0.0, snap_ent=0.0, jack=0.0,
                      same_group=0.70, regularity=1.0, chord=0.80, quad=0.0, fast=0.0)
        # 1/8 层：和弦在反复 = 夹叠
        self.assertEqual(_block_category(repeat=1.0, layer=0.5, **common), "stack")
        # 16 分行：同样的和弦重复，落到切
        self.assertEqual(_block_category(repeat=1.0, layer=0.25, **common), "cut")
        # 12 分行（行间隔 1/3 拍）也不是 1/8 层，按切处理
        self.assertEqual(_block_category(repeat=1.0, layer=0.33, **common), "cut")

    def test_block_exposes_rhythm_repeat(self):
        objects = [(1000 + i * 55, i % 4, None) for i in range(300)]
        bm = parse_osu_text(osu_text(objects, keys=4), "rhythm.osu")
        blocks = build_blocks(build_context(bm), bm.keys)
        self.assertTrue(blocks)
        for b in blocks:
            self.assertGreaterEqual(b.rhythm_repeat, 0.0)
            self.assertLessEqual(b.rhythm_repeat, 1.0)


class JackGapTest(unittest.TestCase):
    def test_missing_previous_note(self):
        self.assertFalse(is_jack_gap(9999.0, 100.0, 500.0, 1))

    def test_unknown_row_gap_uses_fixed_threshold(self):
        self.assertTrue(is_jack_gap(150.0, 9999.0, 500.0, 1))
        self.assertFalse(is_jack_gap(200.0, 9999.0, 500.0, 1))

    def test_sixteenth_layer(self):
        # 行间隔 100ms、拍长 500 → 0.2 拍，属 16 分层
        self.assertTrue(is_jack_gap(100.0, 100.0, 500.0, 1))
        self.assertFalse(is_jack_gap(300.0, 100.0, 500.0, 1))

    def test_eighth_layer_requires_two_row_gap(self):
        # 行间隔 250、拍长 500 → 0.5 拍，同列要隔一行回按（约 2 倍）
        self.assertTrue(is_jack_gap(500.0, 250.0, 500.0, 1))
        self.assertFalse(is_jack_gap(250.0, 250.0, 500.0, 1))
        # 大和弦里的共用列不算叠
        self.assertFalse(is_jack_gap(500.0, 250.0, 500.0, 4))

    def test_slow_layer_is_never_jack(self):
        self.assertFalse(is_jack_gap(1000.0, 1000.0, 500.0, 1))


class BuildContextTest(unittest.TestCase):
    def _bm(self, objects, keys=4):
        return parse_osu_text(osu_text(objects, keys=keys))

    def test_context_matches_object_count(self):
        bm = self._bm([(1000 + i * 125, i % 4, None) for i in range(120)])
        contexts = build_context(bm)
        self.assertEqual(len(contexts), len(bm.objects))
        self.assertTrue(all(c.density_1s > 0 for c in contexts))

    def test_chord_size_counts_simultaneous_notes(self):
        bm = self._bm([(1000, 0, None), (1000, 1, None), (1500, 2, None)])
        contexts = build_context(bm)
        self.assertEqual(contexts[0].chord_size, 2)
        self.assertEqual(contexts[2].chord_size, 1)

    def test_blocks_cover_every_note(self):
        bm = self._bm([(1000 + i * 100, i % 4, None) for i in range(200)])
        contexts = build_context(bm)
        blocks = build_blocks(contexts, bm.keys, [o.is_hold for o in bm.objects])
        assign_coarse(contexts, blocks)
        self.assertEqual(blocks[0].start_index, 0)
        self.assertEqual(blocks[-1].end_index, len(contexts) - 1)
        self.assertTrue(all(c.coarse for c in contexts))

    def test_all_ln_map_is_classified_as_ln(self):
        bm = self._bm([(1000 + i * 250, i % 4, 1400 + i * 250) for i in range(80)])
        contexts = build_context(bm)
        blocks = build_blocks(contexts, bm.keys, [o.is_hold for o in bm.objects])
        self.assertTrue(all(b.category == "ln" for b in blocks))

    def test_empty_beatmap(self):
        bm = parse_osu_text(osu_text([]))
        self.assertEqual(build_context(bm), [])
        self.assertEqual(build_blocks([], 4, []), [])
        self.assertEqual(signature_edges([]), [])

    def test_signature_and_weight(self):
        bm = self._bm([(1000 + i * 125, i % 4, None) for i in range(60)])
        contexts = build_context(bm)
        blocks = build_blocks(contexts, bm.keys, [False] * len(contexts))
        assign_coarse(contexts, blocks)
        edges = signature_edges(contexts, n_bins=3)
        sig = signature(contexts[0], edges)
        self.assertEqual(len(sig), 3)
        self.assertEqual(sig[1], contexts[0].coarse)
        self.assertGreater(difficulty_weight(contexts[0]), 0)

    def test_snap_bucket(self):
        self.assertEqual(_snap_bucket(0.25), "1/16")
        self.assertEqual(_snap_bucket(0.5), "1/8")
        self.assertEqual(_snap_bucket(1.0), "1/4")
        self.assertEqual(_snap_bucket(0.8), "other")

    def test_snap_bucket_triplets_use_note_value(self):
        # 档名 = 一小节里有几个。三连音那几档早先差了一半（0.167 拍写成 1/12），
        # 和玩家说的「24 分音」对不上，这里钉死口径。
        self.assertEqual(_snap_bucket(0.667), "1/6")
        self.assertEqual(_snap_bucket(0.333), "1/12")
        self.assertEqual(_snap_bucket(0.167), "1/24")
        self.assertEqual(_snap_bucket(0.125), "1/32")


class DominantClassTest(unittest.TestCase):
    """整图归类的边界：LN 压倒性 → LN；RC 与 LN 都不占压倒性 → Hybrid。"""

    def test_rc_dominant(self):
        self.assertEqual(dominant_class({"ln": 0.05, "cut": 0.30, "stack": 0.55}), "stack")
        self.assertEqual(dominant_class({"ln": 0.05, "cut": 0.60}), "cut")

    def test_hybrid_band(self):
        # 0.30 是下界（含），0.70 是上界（不含）
        self.assertEqual(dominant_class({"ln": 0.30, "stack": 0.55}), "hybrid")
        self.assertEqual(dominant_class({"ln": 0.48, "cut": 0.30, "tech": 0.22}), "hybrid")
        self.assertEqual(dominant_class({"ln": 0.69, "stack": 0.20}), "hybrid")

    def test_ln_dominant(self):
        self.assertEqual(dominant_class({"ln": 0.70, "cut": 0.20}), "ln")
        self.assertEqual(dominant_class({"ln": 1.0}), "ln")

    def test_hold_ratio_promotes_hybrid(self):
        """长条音符占比高、但块级 LN 没凑够 45% 的图也要算 Hybrid。

        真实案例 TAKER TAKER：38% 的音是长条，按块算只有 23% 的块是 LN 块
        （块里全是长条才判 LN 块），只按块算会把它归到 Jack。
        """
        self.assertEqual(dominant_class({"ln": 0.23, "stack": 0.40, "tech": 0.25}, 0.38), "hybrid")
        # 长条占比高但 LN 块几乎没有 → 不硬凑成 Hybrid
        self.assertEqual(dominant_class({"ln": 0.05, "stack": 0.80}, 0.38), "stack")
        # 长条占比不够 → 还是 RC
        self.assertEqual(dominant_class({"ln": 0.20, "stack": 0.60}, 0.20), "stack")

    def test_zero_share_does_not_crash(self):
        self.assertIn(dominant_class({}), ("cut", "stack", "spam", "tech"))


class SubpatternTest(unittest.TestCase):
    """细分键型是段落级结论：一块只出一个名字，calm 段例外。"""

    def block(self, a, b, cat):
        return Block(start_index=a, end_index=b, start_time=0.0, end_time=1000.0,
                     notes=b - a + 1, jack_ratio=0.0, chord_ratio=0.0,
                     regularity=1.0, snap_entropy=0.0, category=cat)

    def test_one_name_per_block(self):
        """一段 jumpstream 里的单键仍然属于 jumpstream，不单独记成 stream。"""
        ctxs = [
            ctx(index=0, time=0, column=0, chord_mix=(0.5, 0.0, 0.0)),
            ctx(index=1, time=200, column=1, chord_size=2, chord_mix=(0.5, 0.0, 0.0)),
            ctx(index=2, time=400, column=2, chord_size=2, chord_mix=(0.5, 0.0, 0.0)),
            # 这个单键周围双押稀疏，单看它会判 stream
            ctx(index=3, time=600, column=3, chord_mix=(0.1, 0.0, 0.0)),
        ]
        for c in ctxs:
            c.coarse = "cut"
        self.assertEqual(classify(ctxs[3]), "stream")

        assign_subpattern(ctxs, [self.block(0, 3, "cut")])
        self.assertEqual({classify(c) for c in ctxs}, {"jumpstream"})

    def test_calm_keeps_chord_names(self):
        """过渡段没有稳定写法，按押数描述才准确；里面的长条单独标 LN。"""
        ctxs = [
            ctx(index=0, time=0, column=0),
            ctx(index=1, time=200, column=1, chord_size=2),
            ctx(index=2, time=400, column=2, is_hold=True),
            ctx(index=3, time=600, column=3, chord_size=3),
        ]
        for c in ctxs:
            c.coarse = "calm"
        assign_subpattern(ctxs, [self.block(0, 3, "calm")])
        self.assertEqual([classify(c) for c in ctxs], ["single", "jump", "longnote", "hand"])

    def test_ln_block_falls_back_to_mixed_without_holds(self):
        """没有长条尾时间就算不出写法，只能说 mixed，不能硬判一个。"""
        ctxs = [ctx(index=i, time=i * 200.0, column=i % 4) for i in range(4)]
        for c in ctxs:
            c.coarse = "ln"
        assign_subpattern(ctxs, [self.block(0, 3, "ln")])
        self.assertEqual({classify(c) for c in ctxs}, {"lnmixed"})

    def test_chord_names_do_not_win_the_vote(self):
        """整块只有单次双押、没有连打时，不该硬凑成 chordjack。"""
        ctxs = [ctx(index=i, time=i * 200.0, column=i % 4, chord_size=2) for i in range(4)]
        for c in ctxs:
            c.coarse = "stack"
        assign_subpattern(ctxs, [self.block(0, 3, "stack")])
        # 兜底：保留逐音符描述，而不是编一个段落型出来
        self.assertEqual({classify(c) for c in ctxs}, {"jump"})

    def test_vote_does_not_leak_from_overlapping_block(self):
        """块内投票用块自己的分类，不能用被后一块覆盖过的 coarse。

        块之间有 25% 重叠，拿 ctx.coarse 投票会让相邻块的判定串进来——
        实测出现过 tech 块的票里混进 ln 段的长条，界面上就成了「Tech 里 50% 是 LN」。
        """
        ctxs = [ctx(index=i, time=i * 200.0, column=i % 4) for i in range(4)]
        for c in ctxs:
            c.coarse = "ln"          # 模拟重叠区被后面的 ln 块覆盖
        assign_subpattern(ctxs, [self.block(0, 3, "tech")])
        self.assertFalse(any(classify(c).startswith("ln") for c in ctxs))
        self.assertEqual({classify(c) for c in ctxs}, {"single"})


if __name__ == "__main__":
    unittest.main()
