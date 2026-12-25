"""逐帧判定状态机的行为用例。

这些用例钉的是「什么时候判、判成什么」，不是内部实现：物件到期先于按键、
每列每帧只消费一个物件、长条 break 之后还能救回来 —— 每一条都对应
以前那套全局配对器做错的地方。
"""

import unittest

from app.core import mania_engine
from app.core.beatmap import judgement_windows

# OD 5：16 / 49 / 82 / 112 / 136，早按窗口 173
W = judgement_windows(5.0)


def note(t, col=0, end=None):
    return {"column": col, "time": float(t), "end": None if end is None else float(end),
            "hold": end is not None}


def run(objects, frames, keys=4, score_v2=False, windows=None):
    return mania_engine.simulate(objects, frames, windows or W, score_v2=score_v2, keys=keys)


def taps(*pairs):
    """(时间, 掩码) 序列，末尾自动补一帧松开。"""
    out = []
    for t, mask in pairs:
        out.append((float(t), mask))
        out.append((float(t) + 5, 0))
    return out


class RiceTest(unittest.TestCase):
    def test_exact_press_is_perfect(self):
        sim = run([note(1000)], [(1000, 1), (1005, 0)])
        self.assertEqual(sim.notes[0].judgement, "perfect")
        self.assertEqual(sim.notes[0].delta, 0)

    def test_grade_follows_window(self):
        for offset, grade in ((16, "perfect"), (17, "great"), (49, "great"),
                              (50, "good"), (82, "good"), (83, "ok"),
                              (111, "ok")):
            with self.subTest(offset=offset):
                sim = run([note(1000)], [(1000 + offset, 1), (1000 + offset + 5, 0)])
                self.assertEqual(sim.notes[0].judgement, grade)

    def test_expiry_uses_ok_window_not_meh(self):
        # 物件在 start + 100 窗口（112ms）就到期判漏，比 50 窗口（136ms）还早。
        # 这是 stable 的真实行为：晚于 112ms 的按键根本轮不到这颗物件。
        late = run([note(1000)], taps((1112, 1)))
        self.assertEqual(late.notes[0].judgement, "miss")
        edge = run([note(1000)], taps((1110, 1)))
        self.assertEqual(edge.notes[0].judgement, "ok")

    def test_unpressed_note_is_miss(self):
        sim = run([note(1000)], [(2000, 0)])
        self.assertEqual(sim.notes[0].judgement, "miss")
        self.assertFalse(sim.notes[0].press_recorded)

    def test_one_press_per_note(self):
        # 同一列两个物件：第一次按下打中第一个，第二次按下打中第二个
        objs = [note(1000), note(1200)]
        sim = run(objs, taps((1000, 1), (1200, 1)))
        self.assertEqual([n.judgement for n in sim.notes], ["perfect", "perfect"])


class ChordTest(unittest.TestCase):
    def test_four_keys_at_once(self):
        objs = [note(1000, c) for c in range(4)]
        sim = run(objs, [(1000, 0b1111), (1010, 0)])
        self.assertEqual([n.judgement for n in sim.notes], ["perfect"] * 4)
        self.assertEqual(sim.ghosts, [])

    def test_press_without_note_is_ghost(self):
        sim = run([note(1000)], taps((1600, 1)))
        self.assertEqual(sim.notes[0].judgement, "miss")
        self.assertEqual([g[1] for g in sim.ghosts], [0])

    def test_column_beyond_keys_is_ghost(self):
        sim = run([note(1000)], [(1000, 1 << 5), (1010, 0)], keys=4)
        self.assertEqual([g[1] for g in sim.ghosts], [5])


class HoldTest(unittest.TestCase):
    def test_hold_through_tail_is_perfect(self):
        sim = run([note(1000, end=3000)], [(1000, 1), (3000, 1), (3010, 0)])
        n = sim.notes[0]
        self.assertEqual(n.judgement, "perfect")
        self.assertFalse(n.was_broken)

    def test_release_late_is_mirrored(self):
        # 晚松 100ms：stable 把它镜像回尾部再算合并误差，仍在窗口内
        sim = run([note(1000, end=3000)], [(1000, 1), (3100, 0)])
        self.assertEqual(sim.notes[0].judgement, "great")

    def test_early_release_beyond_window_is_miss(self):
        # 提前 300ms 松手（> 50 窗口）→ 最终判漏
        sim = run([note(1000, end=3000)], [(1000, 1), (2700, 0), (5000, 0)])
        self.assertEqual(sim.notes[0].judgement, "miss")

    def test_body_break_caps_at_200(self):
        # 体中松手再按回来：break 之后仍能结算，但封顶 200（V1 是 200，不是 50）。
        # 注意头部误差按**最后一次**按下的时间算，所以重按得越晚降得越多；
        # 这里重按在起手后 20ms，本来该是 great，被 break 压到 good。
        sim = run([note(1000, end=3000)], [(1000, 1), (1010, 0), (1020, 1), (3000, 0)])
        self.assertEqual(sim.notes[0].judgement, "good")
        self.assertTrue(sim.notes[0].was_broken)

    def test_never_pressed_hold_is_miss(self):
        sim = run([note(1000, end=3000)], [(4000, 0)])
        self.assertEqual(sim.notes[0].judgement, "miss")

    def test_score_v2_splits_head_and_tail(self):
        sim = run([note(1000, end=3000)], [(1000, 1), (3000, 0)], score_v2=True)
        n = sim.notes[0]
        self.assertEqual(n.head_judgement, "perfect")
        self.assertEqual(n.judgement, "perfect")


class FrameOrderTest(unittest.TestCase):
    def test_out_of_order_frames_are_sorted(self):
        # 手工构造的帧可能乱序；状态机靠「上一帧按没按」判边沿，必须先排序
        frames = [(1200, 1), (1000, 1), (1205, 0), (1005, 0)]
        sim = run([note(1000), note(1200)], frames)
        self.assertEqual([n.judgement for n in sim.notes], ["perfect", "perfect"])


class LockedColumnTest(unittest.TestCase):
    """已判物件还停在未来时，整列在这一帧不可打（官方 OrderedHitPolicy 的 (A) 分支）。

    这条以前是拿 cursor 线性推进的：cursor 越过那个已判物件之后就再也见不到它，
    于是「提前按下的那一下」会把同一列更靠后的音符判死，一整段连打跟着错位。
    """

    def test_judged_future_note_locks_column(self):
        # A=1000 在 990 被判（perfect）。995 又按一下时 A 已经判过、还停在未来，
        # 这一下不判 B；1095 按准了才轮到 B。
        sim = run([note(1000), note(1100)],
                  [(990, 1), (992, 0), (995, 1), (1000, 0), (1095, 1), (1100, 0)])
        self.assertEqual([n.judgement for n in sim.notes], ["perfect", "perfect"])
        self.assertEqual(sim.notes[1].delta, -5)

    def test_lock_does_not_leak_to_other_columns(self):
        # 封锁只作用于同一列
        sim = run([note(1000, col=0), note(1100, col=1)],
                  [(990, 1), (992, 0), (1095, 2), (1100, 0)])
        self.assertEqual([n.judgement for n in sim.notes], ["perfect", "perfect"])


class ScoreV2PreselectTest(unittest.TestCase):
    """ScoreV2 的「每帧每列预选」：一击只归选中那个物件，别的都不吃。

    官方 updateInputJudgments 前半段先给每列挑一个候选，按下时
    `if (scoreV2 && selected[col] != note) continue;`。没有这一步，「提前按下的
    那一下」会按「最早未判」给更早的物件，后面那个音符就再也等不到按键了。
    """

    def test_press_goes_to_selected_later_note(self):
        # 长条 1000（到 1600）与单点 1200 同列。1150 按下时：
        # limit = min(1000+136, 1199) + max(0, 1200-1000-272) = 1136 < 1150，
        # ⇒ 预选给 1200 的单点，长条被判漏（官方也就是这么判的）。
        sim = run([note(1000, end=1600), note(1200)],
                  [(1150, 1), (1160, 0), (1300, 0)],
                  score_v2=True)
        self.assertEqual(sim.notes[0].judgement, "miss")
        self.assertEqual(sim.notes[1].judgement, "good")
        self.assertEqual(sim.notes[1].press_time, 1150)

    def test_v1_has_no_preselect(self):
        # V1 没有预选：这一击按「最早未判」给长条，单点因此漏掉
        sim = run([note(1000, end=1600), note(1200)],
                  [(1150, 1), (1160, 0), (1300, 0)],
                  score_v2=False)
        self.assertEqual(sim.notes[1].judgement, "miss")

    def test_preselect_only_affects_press_not_release(self):
        # 预选只管「按下归谁」。已经按住的长条，松手照常结算。
        sim = run([note(1000, end=1600)],
                  [(1000, 1), (1200, 0), (1300, 0)],
                  score_v2=True)
        self.assertEqual(sim.notes[0].head_judgement, "perfect")
        self.assertEqual(sim.notes[0].judgement, "miss")   # 提前松到窗口外


class SettleTest(unittest.TestCase):
    def test_settle_keeps_release_time(self):
        """结算时不能假装「这一帧松手了」。

        官方在回放结束后 resyncColumns 只做 `wasHeld = isHeld`，不制造边沿。
        以前这里把 held 全清成 False，等于给按着的长条补了一次松手，
        releaseTime 被改写成结算时刻，V2 尾判凭空好一档——实测一根提前 201ms
        松手、之后再没按回来的长条，官方判漏，我们算成了 meh。
        """
        sim = run([note(1000, end=1600)], [(1000, 1), (1200, 0), (1300, 0)],
                  score_v2=True)
        self.assertTrue(sim.notes[0].was_broken)
        self.assertEqual(sim.notes[0].release_time, 1200)
        self.assertEqual(sim.notes[0].judgement, "miss")


if __name__ == "__main__":
    unittest.main()
