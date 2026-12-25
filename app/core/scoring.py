"""按引擎的结算顺序累计分数、判定与连击。时间均为谱面毫秒。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

GRADES = ("perfect", "great", "good", "ok", "meh", "miss")
CODES = {name: i for i, name in enumerate(GRADES)}
V2_ACC_VALUE = dict(zip(GRADES, (305, 300, 200, 100, 50, 0)))
V2_COMBO_VALUE = {**V2_ACC_VALUE, "perfect": 300}
V1_WEIGHTS = {k: v / 300 for k, v in V2_COMBO_VALUE.items()}

# HitValue / HitBonusValue / HitBonus / HitPunishment
V1_SCORE_TABLE = {
    "perfect": (320, 32, 2, 0),
    "great": (300, 32, 1, 0),
    "good": (200, 16, 0, 8),
    "ok": (100, 8, 0, 24),
    "meh": (50, 4, 0, 44),
    "miss": (0, 0, 0, math.inf),
}
V1_MOD_MULTIPLIER = {"EZ": 0.5, "NF": 0.5, "HT": 0.5}
V1_MOD_DIVIDER = {"HR": 1.08, "DT": 1.1, "NC": 1.1, "FI": 1.06, "HD": 1.06, "FL": 1.06}


@dataclass(slots=True, frozen=True)
class Event:
    index: int  # 谱面物件 ID
    part: str  # tap / hold / head / tail / break / tick
    target: float  # 定位、分段用
    at: float  # 实际结算时刻。相同时间按引擎写入顺序推进
    result: str = ""  # break 和 tick 只影响连击
    delta: float | None = None

    @property
    def hit_delta(self) -> float | None:
        return self.delta if self.result and self.result != "miss" else None

    @property
    def breaks(self) -> bool:
        return self.part == "break" or self.result == "miss"


def peak_combo(events, repaired=frozenset()):
    run = peak = 0
    for event in events:
        if event.part == "break" and event.index in repaired:
            continue
        if event.breaks and event.index not in repaired:
            run = 0
        else:
            run += 1
            peak = max(peak, run)
    return peak


def v1_steps(judgements, mods=None):
    """逐判定累计 V1 分数，投影和双回放共用。"""
    if not judgements:
        return
    mods = set(mods or ())
    if "NC" in mods:
        mods.discard("DT")
    multiplier = math.prod(V1_MOD_MULTIPLIER.get(m, 1.0) for m in mods)
    divider = math.prod(V1_MOD_DIVIDER.get(m, 1.0) for m in mods)
    unit = 500000.0 * multiplier / len(judgements)
    score, bonus = 0.0, 100.0
    for j in judgements:
        base, value, add, penalty = V1_SCORE_TABLE[j]
        bonus = min(100.0, max(0.0, bonus + add - penalty / divider))
        score += unit * (base / 320.0)
        score += unit * (value * math.sqrt(bonus) / 320.0)
        yield round(score)


def v1_score(judgements, mods=None):
    final = 0
    for final in v1_steps(judgements, mods):
        pass
    return final


@lru_cache(maxsize=401)
def combo_multiplier(combo: int) -> float:
    return max(0.5, math.log(max(1, min(combo, 400)), 4))


def v2_score(accuracy, combo_ratio, fraction=1.0, lazer=False):
    """ppy/osu ManiaScoreProcessor.ComputeTotalScore，使用未加模组分数倍率的数值。"""
    combo_weight = 150000 if lazer else 200000
    return round(
        combo_weight * combo_ratio + (1000000 - combo_weight) * accuracy ** (2 + 2 * accuracy) * fraction
    )


def v2_parts(events, *, progress=None, lazer=False):
    total = sum(bool(e.result) for e in events)
    ideal = 300.0 * sum(combo_multiplier(min(i, 400)) for i in range(1, total + 1))
    combo_points = 0.0
    combo = peak = obtained = done = 0
    for e in events:
        if e.breaks:
            combo = 0
        elif e.result:
            combo += 1
            peak = max(peak, combo)
            combo_points += V2_COMBO_VALUE[e.result] * combo_multiplier(min(combo, 400))
        if not e.result:
            continue
        obtained += V2_ACC_VALUE[e.result]
        done += 1
        if progress is not None:
            score = v2_score(obtained / (305 * done), combo_points / ideal, done / total, lazer)
            row = [e.at, CODES[e.result], score]
            if lazer:
                # 跨客户端比较时双方统一用 stable V2 权重。
                row.append(v2_score(obtained / (305 * done), combo_points / ideal, done / total))
            progress.append(row)
    return {
        "accuracy": obtained / (305 * total) if total else 0.0,
        "comboRatio": combo_points / ideal if ideal else 0.0,
        "judgements": total,
        "maxCombo": peak,
    }


def progress_rows(events, mode, mods=None, lazer=False):
    """返回 [实际结算时刻, 六档代码, 累计分]，前端仅按时间二分查询。"""
    if mode == "v1":
        scored = [e for e in events if e.result]
        scores = v1_steps([e.result for e in scored], mods)
        return [[e.at, CODES[e.result], score] for e, score in zip(scored, scores)]
    rows = []
    v2_parts(events, progress=rows, lazer=lazer)
    return rows


def grade(accuracy: float, counts=None) -> str:
    if counts is not None:
        if sum(counts.values()) and not any(counts.get(k, 0) for k in GRADES[2:]):
            return "SS"
    elif accuracy >= 1.0:
        return "SS"
    for floor, rank in ((0.95, "S"), (0.90, "A"), (0.80, "B"), (0.70, "C")):
        if accuracy >= floor:
            return rank
    return "D"


def recorded_rank(info):
    rank = str((info or {}).get("rank") or "").upper()
    rank = {"X": "SS", "XH": "SSH"}.get(rank, rank)
    return rank if rank in ("SSH", "SH", "SS", "S", "A", "B", "C", "D", "F") else None
