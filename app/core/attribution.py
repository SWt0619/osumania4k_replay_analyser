"""失误归因：把每个「有瑕疵的击打」判成 分神 / 节奏感弱 / 超出能力范围 / 随机失手。

设计原则
--------
1. **只用可观测、可复现的量**：误差、局部密度、pattern、邻域行为、同类片段的历史表现。
   没有黑箱；每条判据都能在报告里说清"凭什么这么判"。
2. **判别边界**：
   - 超出能力：失误集中在高密度 / 高难度 pattern 上，**同类片段里他反复吃亏**，
     且错误率随密度上升；成片出现、不像是"掉了一下线"。
   - 节奏感弱：误差**方向稳定地偏**（同一段一直偏早或偏晚），换到不同密度也照样偏；
     失误散布而不是成簇。
   - 分神：失误**成簇突发**、伴随长时间没有输入、难度不高、之后立刻恢复；
     同一类片段平时并不失误。
   - 随机失手：前三类的签名都不成立的残差。它必须单独存在，否则"手抖了一下"
     会被硬塞进另外三类，把那一类的占比抬高。
3. **互相制衡**：四类各自算分，取最高者；证据不足时置信度低，报告里如实标注。
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

from . import patterns
from .labels import CATEGORY_COLOR, CATEGORY_LABEL
from .match import JudgedNote, MatchResult
from .metrics import (
    bucketize,
    clamp,
    density_error_profile,
    mean,
    median,
    runs_test,
    stdev,
    trend_significance,
)

# ---------------------------------------------------------------------------
# 可重拟合参数
#
# 这几个数不是"看着像"定的，是在「真实谱面 + 已知真相」的合成集上做坐标搜索选出来的
# （目标：三类等权的 macro-F1）。改动它们之前先重跑一次归因评测，否则很容易
# 把某一类调好、另一类调坏。
# ---------------------------------------------------------------------------
P_BIN_EXCESS = 0.10        # 绝对失误率要比全谱基线高出多少，才算"这一档是墙"
P_REL_ATTEN = 0.30         # 没到自己的水位时，相对分位项保留多少
P_NO_SIG_PENALTY = 0.45    # 分神没有任何"断片签名"时的衰减
P_RHYTHM_BG = 0.0          # 失误不成簇时的背景分（重拟合结果：给分会挤掉分神类）

@dataclass
class ErrorFeature:
    note: JudgedNote
    ctx: patterns.NoteContext | None
    # 判定口径：v1 / v2。归因按当前口径判断"这一击算不算失误"，
    # 两套会分别跑一遍，页面切换时不用重算。
    mode: str = "v1"
    density: float = 0.0
    density_pct: float = 0.0
    difficulty: float = 0.0
    difficulty_pct: float = 0.0
    pattern: str = "散音"
    # 所属大类的名字（叠 / 乱 / 切 / tech / 长条 / 过渡），给"同类片段"这类说法用
    category: str = ""
    subdivision: float = 99.0

    errors_near_1_5s: int = 0
    severe_near_1_5s: int = 0
    errors_near_4s: int = 0
    is_tail: bool = False
    map_gap_before: float = 0.0
    gap_before: float = 0.0
    gap_before_ratio: float = 0.0     # gap_before / max(典型间隔, 谱面本身休止间隔)
    gap_after: float = 0.0
    rate: float = 1.0
    od_scale: float = 1.0

    recent_mean: float = 0.0
    recent_abs_median: float = 0.0
    baseline_abs: float = 0.0        # 这个玩家的常态离散（全局 |误差| 中位），用于判断"突然偏很远"
    recent_stdev: float = 0.0
    recent_sign_consistency: float = 0.5
    passage_bias: float = 0.0
    passage_ur: float = 0.0
    passage_error_rate: float = 0.0   # ±4s 窗口内的失误比例

    density_bin_err: float = 0.0      # 与它同密度档的失误率（局部能力墙的直接证据）
    dens_corr: float = 0.0            # 局部窗口内 |误差| 与密度的相关系数（能力墙的经典指纹）
    out_frac: float = 0.0             # 局部窗口内的离群误差占比（分神的经典指纹）
    sig_err_rate: float = 0.0
    sig_count: int = 0
    sig_rel: float = 0.0              # 同类片段失误率 / 全局失误率（>1 表示这是他的常规弱点）

    recovery: float = 0.0

    # ---- 「能力崩盘」的两个直接指纹（用户指定必须优先判能力） ----
    jack_run_len: int = 0             # 本失误所在同列连打链的长度（>=3 才算）
    jack_run_pos: int = 0             # 链内位置（0 = 第一个音）
    jack_collapse: bool = False       # 链的后半程才爆 200/漏：前面的音都打干净了
    late_streak: int = 0              # 漏接前连续偏晚（>10ms）的击打数
    late_collapse: bool = False       # 连续偏晚之后直接漏接


@dataclass
class Attribution:
    note: JudgedNote
    category: str
    scores: dict[str, float]
    confidence: float
    reasons: list[str] = field(default_factory=list)
    secondary: str | None = None      # 次要成因（两类都很显著时给出来，避免"单一标签"的误导）

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "label": CATEGORY_LABEL.get(self.category, self.category),
            "color": CATEGORY_COLOR.get(self.category, "#999"),
            "confidence": round(self.confidence, 2),
            "scores": {k: round(v, 3) for k, v in self.scores.items()},
            "reasons": self.reasons,
            "secondary": self.secondary,
            "secondaryLabel": CATEGORY_LABEL.get(self.secondary, "") if self.secondary else "",
        }


# --------------------------------------------------------------------------- 特征


def _rolling_stats(notes: list[JudgedNote], k: int = 8):
    """滚动统计仅使用单点/长条头按下误差，避免长条尾松手误差污染周围节奏判断。"""
    out_mean = [0.0] * len(notes)
    out_absmed = [0.0] * len(notes)
    out_std = [0.0] * len(notes)
    tap_deltas: list[float] = []
    for i, note in enumerate(notes):
        seg = tap_deltas[-k:]
        if seg:
            out_mean[i] = mean(seg)
            out_absmed[i] = median([abs(d) for d in seg])
            out_std[i] = stdev(seg)
        if note.error_part != "tail" and note.delta is not None:
            tap_deltas.append(note.delta)
    return out_mean, out_absmed, out_std


def _build_jack_chains(
    notes: list[JudgedNote], by_obj: dict[int, patterns.NoteContext]
) -> tuple[list[int], dict[int, list[int]]]:
    """同列连打链：同列、相邻间隔够快（`patterns.is_jack_gap`，按各自拍长判断）的连续段。

    判定序列已按时间排好，逐列记住上一条即可 O(n) 建链——
    逐条往回扫会在同列密集的谱面上退化成 O(n²)。

    阈值用谱面上下文里的拍长而不是固定毫秒：慢歌的 1/8 与快歌的 1/16
    在绝对时间上可以相等，只有按拍长算才能判断"这是不是同一档手速"。
    """
    prev_same_col = [-1] * len(notes)
    last_in_col: dict[int, int] = {}
    for i, n in enumerate(notes):
        if n.error_part == "tail":
            continue
        j = last_in_col.get(n.column, -1)
        if j >= 0:
            ctx = by_obj.get(n.obj_index)
            gap = n.note_time - notes[j].note_time
            if patterns.is_jack_gap(gap, ctx.row_gap if ctx else 0.0,
                                   ctx.beat_length if ctx else 0.0,
                                   ctx.chord_size if ctx else 1):
                prev_same_col[i] = j
        last_in_col[n.column] = i

    chain_id = [-1] * len(notes)
    chain_members: dict[int, list[int]] = {}
    for i in range(len(notes)):
        if prev_same_col[i] == -1:
            chain_id[i] = i
            chain_members[i] = [i]
        else:
            chain_id[i] = chain_id[prev_same_col[i]]
            chain_members[chain_id[i]].append(i)
    return chain_id, chain_members


def _late_streaks(notes: list[JudgedNote], mode: str = "v1", rate: float = 1.0) -> list[int]:
    """只认连续、逐次变晚的不同击打时刻。固定偏移、松手和同一和弦不构成加速掉拍。"""
    out = [0] * len(notes)
    streak = 0
    last_t = last_d = None
    late_floor = 10.0 * max(0.5, float(rate or 1.0))
    for i, note in enumerate(notes):
        if note.error_part == "tail":
            continue
        if note.judged(mode) == "miss":
            if last_t is not None and last_t < note.note_time:
                out[i] = streak
            streak, last_d = 0, None
        elif note.delta is None or note.delta <= late_floor:
            streak, last_d = 0, None
        elif note.note_time != last_t:
            streak = streak + 1 if last_d is not None and note.delta > last_d else 1
            last_d = note.delta
        last_t = note.note_time
    return out


def _signature_stats(notes: list[JudgedNote], by_obj: dict, sig_edges: list[float],
                     mode: str = "v1") -> dict[tuple, list[int]]:
    """同类片段的历史表现：签名 → [总条数, 失误条数]。"""
    stats: dict[tuple, list[int]] = {}
    for n in notes:
        c = by_obj.get(n.obj_index)
        if c is None:
            continue
        bucket = stats.setdefault(patterns.signature(c, sig_edges), [0, 0])
        bucket[0] += 1
        if n.is_flaw_for(mode):
            bucket[1] += 1
    return stats


class _WindowStats:
    """±8 秒窗口里「|误差| 与密度的相关性」和「离群误差占比」。

    这两个量描述的是"附近这一片"，按 500ms 分桶缓存即可：失误密集时同一秒会重合很多次，
    逐个失误重扫窗口在 4000+ 失误的谱面上要 800ms，缓存后降到几十毫秒。
    """

    def __init__(self, notes: list[JudgedNote], note_times: list[float], by_obj: dict):
        self._notes = notes
        self._times = note_times
        self._by_obj = by_obj
        self._cache: dict[int, tuple[float, float]] = {}

    def at(self, t: float) -> tuple[float, float]:
        key = int(t // 500)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        center = key * 500 + 250
        lo = bisect.bisect_left(self._times, center - 8000)
        hi = bisect.bisect_right(self._times, center + 8000)
        pairs = []
        for x in self._notes[lo:hi]:
            if x.error_part == "tail":
                continue
            cx = self._by_obj.get(x.obj_index)
            if cx is not None and x.delta is not None:
                pairs.append((cx.density_1s, abs(x.delta)))

        corr_v = 0.0
        out_v = 0.0
        if len(pairs) >= 10:
            xs = [p[0] for p in pairs]
            ys = [p[1] for p in pairs]
            mx, my = mean(xs), mean(ys)
            sx = stdev(xs)
            sy = stdev(ys)
            if sx > 1e-6 and sy > 1e-6:
                cov = sum((a - mx) * (b - my) for a, b in pairs) / len(pairs)
                corr_v = clamp(cov / (sx * sy), -1.0, 1.0)
            med = median(ys)
            mad = median([abs(v - med) for v in ys]) or 1.0
            rsd = mad / 0.6745 or 1.0
            out_v = sum(1 for v in ys if abs(v - med) > 3.0 * rsd) / len(ys)
        self._cache[key] = (corr_v, out_v)
        return corr_v, out_v


@dataclass
class _FeatureContext:
    """算特征时全谱范围的共享数据。

    这些量对每个失误都一样，循环里重算一遍既慢又容易写出两套口径，
    所以统一在 build_features 里算一次，用这个对象传下去。
    """

    notes: list[JudgedNote]
    by_obj: dict
    presses: list[float]
    note_times: list[float]
    flaw_times: list[float]
    severe_times: list[float]
    recent_mean: list[float]
    recent_absmed: list[float]
    recent_std: list[float]
    sig_edges: list[float]
    sig_stats: dict[tuple, list[int]]
    global_rate: float
    global_bias: float
    global_abs_median: float
    late_fraction: float
    density_sorted: list[float]
    weight_sorted: list[float]
    weight_by_index: dict[int, float]
    profile_bins: list[dict]
    bin_edges: list[float]
    chain_id: list[int]
    chain_members: dict[int, list[int]]
    late_streak: list[int]
    window: _WindowStats
    mode: str = "v1"
    rate: float = 1.0
    od_scale: float = 1.0

    def pct(self, value: float, vals: list[float]) -> float:
        if not vals:
            return 0.0
        return bisect.bisect_left(vals, value) / len(vals)


def _build_feature_context(match: MatchResult, contexts: list[patterns.NoteContext],
                           profile_bins: list[dict], mode: str = "v1",
                           rate: float = 1.0) -> _FeatureContext:
    notes = match.notes
    by_obj = {c.index: c for c in contexts}
    # 同一个纯函数算两遍（分位排序 + 逐条赋值）会得到两份可能不同步的数，所以只算一遍
    weight_by_index = {c.index: patterns.difficulty_weight(c) for c in contexts}
    recent_mean, recent_absmed, recent_std = _rolling_stats(notes)
    sig_edges = patterns.signature_edges(contexts, n_bins=3) if contexts else []
    chain_id, chain_members = _build_jack_chains(notes, by_obj)
    rate_v = max(0.5, float(rate or 1.0))
    win_good = float((match.windows or {}).get("good") or 103.0)
    od_scale = clamp(win_good / 103.0, 0.70, 1.35)
    # 整局节奏基线只取按下（非 tail）误差，防止 LN 松手习惯带偏整局偏移
    tap_deltas = [n.delta for n in notes if n.error_part != "tail" and n.delta is not None]
    if not tap_deltas:
        tap_deltas = [n.delta for n in notes if n.delta is not None]
    late_floor = 10.0 * rate_v
    return _FeatureContext(
        notes=notes,
        by_obj=by_obj,
        presses=sorted(n.press_time for n in notes if n.press_time is not None),
        note_times=[n.note_time for n in notes],
        flaw_times=[n.note_time for n in notes if n.is_flaw_for(mode)],
        severe_times=[n.note_time for n in notes if n.is_error_for(mode)],
        recent_mean=recent_mean,
        recent_absmed=recent_absmed,
        recent_std=recent_std,
        sig_edges=sig_edges,
        sig_stats=_signature_stats(notes, by_obj, sig_edges, mode),
        global_rate=sum(1 for n in notes if n.is_flaw_for(mode)) / max(1, len(notes)),
        # 整局中位偏差：用来区分"整局都在偏"（节奏）和"这一带比平常更晚"（被拖垮）
        global_bias=median(tap_deltas) if tap_deltas else 0.0,
        global_abs_median=median([abs(d) for d in tap_deltas]) if tap_deltas else 0.0,
        # 整局有多大比例的音"明显偏晚"。用来区分"整局都晚"（节奏）和"某一段被拖垮"（能力）
        late_fraction=(
            sum(1 for d in tap_deltas if d > late_floor) / max(1, len(tap_deltas))
        ),
        density_sorted=sorted(c.density_1s for c in contexts) if contexts else [],
        weight_sorted=sorted(weight_by_index.values()),
        weight_by_index=weight_by_index,
        profile_bins=profile_bins,
        bin_edges=[b["low"] for b in profile_bins[1:]],
        chain_id=chain_id,
        chain_members=chain_members,
        late_streak=_late_streaks(notes, mode, rate_v),
        window=_WindowStats(notes, [n.note_time for n in notes], by_obj),
        mode=mode,
        rate=rate_v,
        od_scale=od_scale,
    )


def _fill_context_feature(f: ErrorFeature, ctx: _FeatureContext) -> None:
    """这一击"处在什么难度的什么地方"。"""
    c = f.ctx
    if c is None:
        return
    f.density = c.density_1s
    f.density_pct = ctx.pct(c.density_1s, ctx.density_sorted)
    f.difficulty = ctx.weight_by_index.get(c.index, patterns.difficulty_weight(c))
    f.difficulty_pct = ctx.pct(f.difficulty, ctx.weight_sorted)
    f.pattern = patterns.pattern_label(c)
    f.category = patterns.CATEGORY_LABEL.get(c.coarse, "") or f.pattern
    f.subdivision = c.subdivision


def _fill_neighborhood(f: ErrorFeature, i: int, ctx: _FeatureContext) -> None:
    """这一击前后的行为：失误密度、停顿、滚动偏差、局部窗口、之后是否恢复。"""
    notes = ctx.notes
    n = notes[i]
    t = n.note_time
    f.is_tail = (n.error_part == "tail")
    f.rate = ctx.rate
    f.od_scale = ctx.od_scale

    f.errors_near_1_5s = bisect.bisect_right(ctx.flaw_times, t + 1500) - bisect.bisect_left(ctx.flaw_times, t - 1500) - 1
    f.severe_near_1_5s = (
        bisect.bisect_right(ctx.severe_times, t + 1500)
        - bisect.bisect_left(ctx.severe_times, t - 1500)
        - (1 if n.is_error_for(ctx.mode) else 0)
    )
    f.errors_near_4s = bisect.bisect_right(ctx.flaw_times, t + 4000) - bisect.bisect_left(ctx.flaw_times, t - 4000) - 1

    # 谱面本身距离上一个物件的间隔：休止/间奏（Break）后第一个音不该被算成"玩家停手"。
    prev_note_idx = bisect.bisect_left(ctx.note_times, t) - 1
    f.map_gap_before = (t - ctx.note_times[prev_note_idx]) if prev_note_idx >= 0 else 0.0

    idx = bisect.bisect_left(ctx.presses, t)
    prev_press = ctx.presses[idx - 1] if idx > 0 else None
    next_press = ctx.presses[idx] if idx < len(ctx.presses) else None
    has_prev = prev_press is not None
    if f.is_tail:
        # 长条尾判期间玩家一直按着键，不能把按住长条的时长算成「出错前手停了」
        f.gap_before = 0.0
        f.gap_before_ratio = 0.0
    else:
        f.gap_before = (t - prev_press) if has_prev else 0.0
        typical = 1000.0 / max(1.0, f.density)
        # 与谱面自身休止间隔取大者：谱面本来就没音的空白期不算玩家走神停手
        expected = max(60.0, typical, f.map_gap_before)
        f.gap_before_ratio = (f.gap_before / expected) if has_prev else 0.0
    f.gap_after = (next_press - t) if next_press is not None else 4000.0

    f.recent_mean = ctx.recent_mean[i]
    f.recent_abs_median = ctx.recent_absmed[i]
    # 分神窗口里连续几击都偏得很远时，"最近几击的中位"本身已经被污染了，
    # 拿它当基准会让窗口内的每一击都不算"突然"。取两者较小值当常态基线。
    f.baseline_abs = min(f.recent_abs_median, ctx.global_abs_median) if f.recent_abs_median else ctx.global_abs_median
    f.recent_stdev = ctx.recent_std[i]

    if not f.is_tail:
        seg = [x.delta for x in notes[max(0, i - 10) : i]
               if x.error_part != "tail" and x.delta is not None][-8:]
        if seg and n.delta is not None:
            f.recent_sign_consistency = sum(1 for d in seg if (d < 0) == (n.delta < 0)) / len(seg)

    lo = bisect.bisect_left(ctx.note_times, t - 4000)
    hi = bisect.bisect_right(ctx.note_times, t + 4000)
    win = notes[lo:hi]
    if hi - lo > PASSAGE_WINDOW_CAP:
        # 退化谱面（所有物件挤在同一时刻）或坏文件会让这个窗口装下整张图，
        # 那么"每个失误扫一遍窗口"就退化成 O(n²)：20k 失误实测 37 秒、50k 要几分钟。
        # 正常谱面 4 秒内只有几十个物件，永远走不到这个分支；真走到就等距抽样，
        # 保住"这一片大概什么水平"，代价是精度。
        win = notes[lo:hi:(hi - lo) // PASSAGE_WINDOW_CAP + 1]
    wd = [x.delta for x in win if x.error_part != "tail" and x.delta is not None]
    if wd:
        f.passage_bias = median(wd)
        f.passage_ur = stdev(wd) * 10
    if win:
        f.passage_error_rate = sum(1 for x in win if x.is_flaw_for(ctx.mode)) / len(win)

    if ctx.profile_bins:
        # 与 density_error_profile 共用右侧分档。空档已被移除，以保留档的下界作切点。
        idx = bucketize(f.density, ctx.bin_edges)
        f.density_bin_err = ctx.profile_bins[idx]["errorRate"]

    if f.ctx is not None:
        key = patterns.signature(f.ctx, ctx.sig_edges)
        total, errs = ctx.sig_stats.get(key, (0, 0))
        f.sig_count = total
        f.sig_err_rate = (errs / total) if total else 0.0
        f.sig_rel = (f.sig_err_rate / ctx.global_rate) if ctx.global_rate > 0 else 0.0

    f.dens_corr, f.out_frac = ctx.window.at(t)

    after = notes[i + 1 : i + 7]
    if after:
        f.recovery = sum(1 for x in after if not x.is_flaw_for(ctx.mode)) / len(after)


def _fill_fingerprints(f: ErrorFeature, i: int, ctx: _FeatureContext) -> None:
    """两个"能力崩盘"的直接指纹（用户要求这两种表现优先判能力）。"""
    # 指纹 1：同列连打链「后半程才崩」
    # ≥4 连、链头前两击打干净，从第 3 击起无论爆 200 / 100 / 50 还是漏接都算连打耐力崩盘
    # （以前只认 good/miss 漏掉了 100/50，且连续崩时只命中第一下）。
    members = ctx.chain_members.get(ctx.chain_id[i], [i])
    run_len = len(members)
    run_pos = members.index(i)
    if (not f.is_tail and run_len >= 4 and run_pos >= 2
            and f.note.severity_for(f.mode) >= 1):
        head = members[:2]
        if all(ctx.notes[j].severity_for(f.mode) == 0 for j in head):
            f.jack_run_len = run_len
            f.jack_run_pos = run_pos
            f.jack_collapse = True

    # 指纹 2：连续偏晚之后漏接
    f.late_streak = ctx.late_streak[i]
    global_late = ctx.late_fraction >= 0.5 and abs(ctx.global_bias) >= 25.0 * ctx.rate
    f.late_collapse = (not f.is_tail and f.late_streak >= 3 and not global_late
                       and f.recent_mean > ctx.global_bias)


def build_features(
    match: MatchResult, contexts: list[patterns.NoteContext],
    profile_bins: list[dict] | None = None, mode: str = "v1", rate: float = 1.0
) -> list[ErrorFeature]:
    """给每个"有瑕疵"的击打算一组可解释的特征（完美击打不需要归因，直接跳过）。"""
    if not match.notes:
        return []
    ctx = _build_feature_context(match, contexts, profile_bins or [], mode, rate=rate)

    feats: list[ErrorFeature] = []
    for i, n in enumerate(ctx.notes):
        if not n.is_flaw_for(mode):
            continue
        f = ErrorFeature(note=n, ctx=ctx.by_obj.get(n.obj_index), mode=mode)
        _fill_context_feature(f, ctx)
        _fill_neighborhood(f, i, ctx)
        _fill_fingerprints(f, i, ctx)
        feats.append(f)
    return feats


# --------------------------------------------------------------------------- 打分


def _calm_rate(profile: dict) -> float:
    """这个人"打得顺"时的失误率：取样本足够的密度档里最低的那一档。

    用它当能力墙的基线，而不是整局平均失误率 —— 后者会被墙本身抬高。
    """
    bins = [b for b in (profile.get("density_profile") or []) if int(b.get("count") or 0) >= 10]
    if not bins:
        return float(profile.get("flaw_rate", 0.0) or 0.0)
    return min(float(b.get("errorRate", 0.0) or 0.0) for b in bins)


def _ability_density_terms(f: ErrorFeature, profile: dict, reasons: list[str]) -> tuple[float, float, float]:
    """能力证据之一：绝对密度有没有越过自己的稳定上限、这一档失误率高出多少。

    返回（这部分得分, structural, bin_err）。后两个值后面还要用：
    structural 描述"这一档的高失误率是结构性的、还是几秒走神临时抬起来的"，
    bin_err 是"这一档确实比平时难"的强度，第 7 条拿它当门。
    """
    s = 0.0
    # 1) 绝对密度是否越过"自己的稳定上限"
    ceiling = float(profile.get("ceiling", 0.0) or 0.0)
    excess = clamp((f.density - ceiling) / max(2.0, ceiling * 0.6), 0.0, 1.0) if ceiling > 0 else 0.0
    s += 0.26 * excess
    if excess >= 0.35:
        # 措辞上刻意不写「你的稳定上限是 X NPS」：那句话暗含"换个谱也成立"，
        # 而单张图推不出这个结论（同 NPS 不同键型难度能差一大截）。
        # 这里只说"本局"——这局的密度-失误剖面确实在这里拐了个弯。
        reasons.append("这一段密度 %.1f NPS，超过了本局的稳定水位（约 %.1f NPS）" % (f.density, ceiling))

    # 2) 这一密度档的失误率相对全谱平均高多少（倍数，而不是绝对百分比）
    #    用绝对阈值（>=10%）等于假设"这局一定有大量失误"：99% 准确率的局里
    #    最差的一档也就 3%，永远拿不到分，能力证据被系统性埋掉。
    #    两种口径取大者：高失误率的局看绝对档（50% 就是墙），
    #    高准确率的局看倍数（3% vs 全谱 1.2% 同样是墙）。
    #
    #    但绝对档必须先**减掉全谱基线**：整局系统性偏 50ms 的局，90% 的音都是
    #    瑕疵，每一档的失误率都是 0.9——那不是"这一档特别难"，而是"整局都这样"。
    #    不减基线的话，每一条失误都能白拿 0.22，节奏问题会被整段判成能力墙。
    # 基线的选择很关键：不能用"整局平均失误率"——能力墙会把平均值一起抬高，
    # 于是墙越高、基线越高、lift 越接近 1，最后什么都测不出来（实测 ability_dense
    # 的召回从 0.8 掉到 0.42 就是这个原因）。用**最轻松那一档**的失误率当基线：
    # 它代表"这个人打得顺的时候有多准"，墙是相对它立起来的。
    floor_rate = _calm_rate(profile)
    # 提高底噪门槛（0.4% → 1.5%）并要求绝对涨幅 ≥ 2.5 个百分点：
    # 否则 99.8% 高手局里 0.0% vs 1.0% 会被放大成 2.5 倍假能力墙。
    base_rate = max(0.015, floor_rate)
    bin_lift = f.density_bin_err / base_rate
    bin_excess = f.density_bin_err - floor_rate
    bin_abs = clamp((bin_excess - P_BIN_EXCESS) / 0.30, 0.0, 1.0)
    bin_rel = clamp((bin_lift - 1.5) / 1.3, 0.0, 1.0) if bin_excess >= 0.025 else 0.0
    bin_err = max(bin_abs, bin_rel)
    # 但"这一档失误率高"也可能是**几秒走神**造成的：走神窗口会把它覆盖的那些
    # 密度档一起抬高，制造出一个假的能力墙。区分点是时间局部性 ——
    # 附近这一小段明显比整局烂，那是断片；整局各处都烂，才是墙。
    global_flaw = max(0.01, float(profile.get("flaw_rate", 0.0) or 0.0))
    spike = clamp((f.passage_error_rate - 2.0 * global_flaw) / max(0.05, global_flaw), 0.0, 1.0)
    structural = 1.0 - 0.6 * spike
    s += 0.22 * bin_err * structural
    if bin_lift >= 2.0 and bin_excess >= 0.03:
        reasons.append("这一密度档失误率 %.1f%%，明显高于轻松段（%.1f%%）" % (
            f.density_bin_err * 100, floor_rate * 100))
    return s, structural, bin_err


def _ability_pattern_terms(f: ErrorFeature, profile: dict, reasons: list[str]) -> float:
    """相对分位、同类片段、键型要求、全谱趋势、误差随密度上升，这五项都不需要 structural。"""
    s = 0.0

    # 3) 相对分位（只在"本图确实出现掉准分界，且这一处顶到分界附近"时满额计分）。
    #    以前 ceiling <= 0 时把 at_ceiling 判成 True，导致 99.8% 零瓶颈局里所有高密度段白拿满分。
    ceiling = float(profile.get("ceiling", 0.0) or 0.0)
    dens = clamp((f.density_pct - 0.55) / 0.45, 0.0, 1.0)
    diff = clamp((f.difficulty_pct - 0.55) / 0.45, 0.0, 1.0)
    at_ceiling = ceiling > 0 and f.density >= ceiling * 0.85
    s += (0.14 * dens + 0.10 * diff) * (1.0 if at_ceiling else P_REL_ATTEN)
    if f.density_pct >= 0.85 and at_ceiling:
        reasons.append("密度处在全谱 %d%% 分位" % round(f.density_pct * 100))

    # 4) 同类片段是不是他的常规弱点（全局失误率不高时才有区分度）
    if f.sig_count >= 5:
        rel = clamp((f.sig_rel - 1.1) / 2.2, 0.0, 1.0)
        s += 0.16 * rel
        if f.sig_rel >= 2.0 and f.sig_err_rate >= 0.12:
            reasons.append("同类片段（%s）失误率 %.0f%%，是全局平均的 %.1f 倍" % (
                f.category or f.pattern, f.sig_err_rate * 100, f.sig_rel))

    # 5) pattern 本身的要求
    if f.ctx is not None:
        pat = 0.0
        if f.ctx.is_jack:
            pat = 1.0
        elif f.ctx.is_trill:
            pat = 0.75
        elif f.ctx.chord_size >= 3:
            pat = 0.55
        elif f.ctx.is_stream:
            pat = 0.45
        s += 0.10 * pat
        if pat >= 0.75:
            reasons.append("这里是%s，对速度要求最高" % f.pattern)

    # 6) 整局的密度—失误趋势
    trend = profile.get("trend", {})
    if trend.get("slope_score", 0) > 0.1:
        s += 0.08 * clamp(trend["slope_score"], 0.0, 1.0)
        if trend.get("jump", 0) > 0.10:
            reasons.append("高密度段的失误率比低密度段高 %.0f 个百分点" % (trend["jump"] * 100))

    # 6.5) |误差| 随密度上升（能力墙的经典指纹）
    corr_gain = clamp((f.dens_corr - 0.22) / 0.35, 0.0, 1.0)
    s += 0.14 * corr_gain
    if f.dens_corr >= 0.35:
        reasons.append("这一带误差大小随难度上升（相关 %.2f），是典型的能力墙特征" % f.dens_corr)
    return s


def _ability_collapse_terms(f: ErrorFeature, reasons: list[str]) -> float:
    """两个「能力崩盘」指纹：同列链后半程才崩、连续偏晚之后漏接。

    这两种形状只在"手跟不上"时出现，所以单项权重给得高；
    _decide() 里还会把它们抬成能力类的地板分。
    """
    s = 0.0
    # 8) 同列连打链「后半程才崩」（用户指定优先判能力）
    #    同列连打对的是**手指爆发与耐力**：链开头还能跟上、拉到一半开始爆 200/漏，
    #    说明手上限就在这条链附近——这跟"偏了一个固定值"的节奏问题是两回事。
    if f.jack_collapse:
        s += 0.28
        j_word = {"miss": "漏了", "meh": "爆了 50", "ok": "爆了 100", "good": "爆了 200"}.get(
            f.note.judged(f.mode), "掉准了"
        )
        reasons.append(
            "纵连（%d 连）后半程崩盘：第 %d 击直接%s，是手指爆发/耐力跟不上这条链"
            % (f.jack_run_len, f.jack_run_pos + 1, j_word)
        )

    # 9) 连续偏晚之后漏接（用户指定优先判能力）
    #    被越拖越晚、最后一格彻底没按到——固定偏移不会以"漏"收尾，这只能是跟得上/跟不上的问题。
    if f.late_collapse:
        s += 0.26
        reasons.append(
            "漏接前连续 %d 次击打逐次变晚（均超过 10ms），可能已接近本段速度上限" % f.late_streak
        )
    return s


def _score_ability(f: ErrorFeature, profile: dict) -> tuple[float, list[str]]:
    """超出能力范围：密度越线、这一档失误率高、同类片段反复吃亏、崩盘指纹。

    拆成三组是因为证据来源不同（单点密度 / 全谱结构 / 局部形状）。
    每组按原有顺序往同一个 reasons 列表里追加，报告里取前三条时不会换位。
    """
    reasons: list[str] = []
    s, structural, bin_err = _ability_density_terms(f, profile, reasons)
    s += _ability_pattern_terms(f, profile, reasons)

    # 7) 持续性：周围一大片也在错（用 bin_err 而不是原始失误率：
    #    整局都烂的时候"附近也在错"不含任何信息）
    if f.errors_near_4s >= 4 and bin_err >= 0.10:
        s += 0.08 * structural
        reasons.append("前后 4 秒内错了 %d 个，是一整段跟不上" % (f.errors_near_4s + 1))

    # 7b) 1.5 秒内连着错、而且中间手没停过：需要难度/严重度门控，不能无条件砸 +0.30。
    #     低密度段手滑串出 3 个 200、或高准度局里轻微偏拍，不该直接判成"超出能力范围"。
    ceiling = float(profile.get("ceiling", 0.0) or 0.0)
    at_ceiling = ceiling > 0 and f.density >= ceiling * 0.85
    hard_spot = at_ceiling or f.density_pct >= 0.60 or f.difficulty_pct >= 0.60
    uniform_shift = (abs(f.recent_mean) >= 20.0 * f.rate and f.recent_sign_consistency >= 0.85)
    paused = (f.gap_before_ratio >= 2.5 and f.gap_before >= 900)
    if f.errors_near_1_5s >= 2 and not paused and not uniform_shift and (hard_spot or f.severe_near_1_5s >= 1):
        flaw_rate = float(profile.get("flaw_rate", 0.0) or 0.0)
        mild_clean = (flaw_rate < 0.02 and f.note.severity_for(f.mode) == 1 and f.severe_near_1_5s == 0)
        burst_gain = 0.12 + 0.06 * min(1.0, f.severe_near_1_5s / 2.0) + 0.06 * max(f.density_pct, f.difficulty_pct)
        if mild_clean:
            burst_gain *= 0.45
        s += burst_gain
        if burst_gain >= 0.14:
            reasons.append("1.5 秒内连着错了 %d 个（中间手没停），这一段衔接压力较大" % (f.errors_near_1_5s + 1))

    eff_abs_med = f.recent_abs_median / max(0.5, f.rate)
    if eff_abs_med > 16 * f.od_scale:
        s += 0.06 * clamp((eff_abs_med - 16 * f.od_scale) / (30.0 * f.od_scale), 0.0, 1.0)

    # 7c) 耐力不足：仅在真正触发耐力下降的区间 [lateFrom, toTime] 且同键型段内加分，
    #     不能因为前中段出现过一次耐力下降，就把整首歌剩下的失误全记到耐力头上。
    st = profile.get("stamina") or {}
    coarse = f.ctx.coarse if f.ctx is not None else ""
    if _in_stamina_window(st, f.note.note_time, coarse):
        s += 0.18
        if is_stamina_hint(st, f.note.obj_index):
            reasons.insert(0, STAMINA_HINT)

    s += _ability_collapse_terms(f, reasons)
    return clamp(s, 0.0, 1.0), reasons


def _is_complex_subdivision(sub: float) -> bool:
    """是否为非二等分复杂细分（如三连音 1/3、1/6、1/12 等）。"""
    if sub <= 0.04 or sub > 0.60:
        return False
    inv = 1.0 / sub
    nearest = round(inv)
    return nearest >= 3 and nearest % 3 == 0 and abs(inv - nearest) <= 0.15


def _score_rhythm(f: ErrorFeature, profile: dict) -> tuple[float, list[str]]:
    reasons: list[str] = []
    s = 0.0

    # 按真实感知时间（除以 rate）与 OD 窗口尺度做归一化
    norm = max(0.5, f.rate) * f.od_scale

    # 越难的地方，"整体偏晚"越可能是跟不上（能力），而不是拍子没对齐。
    hard = clamp((f.difficulty_pct - 0.45) / 0.55, 0.0, 1.0)
    base_rate = max(0.015, float(profile.get("flaw_rate", 0.0) or 0.0))
    bin_lift = f.density_bin_err / base_rate
    conc = clamp((bin_lift - 1.2) / 1.8, 0.0, 1.0)
    bias_gate = 1.0 - 0.55 * hard * conc

    eff_passage_bias = f.passage_bias / norm
    eff_recent_mean = f.recent_mean / norm
    bias = max(abs(eff_passage_bias), abs(eff_recent_mean) * 0.8)
    s += 0.26 * clamp(bias / 26.0, 0.0, 1.0) * bias_gate
    if abs(eff_passage_bias) >= 10:
        reasons.append("这一带击打整体%s约 %.0fms" % ("偏晚" if f.passage_bias > 0 else "偏早", abs(f.passage_bias)))

    magnitude_gate = clamp(abs(eff_recent_mean) / 12.0, 0.0, 1.0)
    cons = clamp((f.recent_sign_consistency - 0.62) / 0.38, 0.0, 1.0) * magnitude_gate
    s += 0.20 * cons * (1.0 - 0.35 * hard)
    if cons >= 0.7:
        reasons.append("最近 8 次击打几乎都在%s（%d%% 同向，均值 %.0fms）" % (
            "偏晚" if f.recent_mean > 0 else "偏早",
            round(f.recent_sign_consistency * 100),
            abs(f.recent_mean)))

    # 用「带符号均值的绝对值 / 标准差」测系统偏移信噪比，
    # 以前用 abs_median / stdev 会把 +20/-20/+20/-20 的纯手抖误判成节奏偏移。
    if f.recent_stdev > 0 and abs(f.recent_mean) > 0:
        ratio = clamp(abs(f.recent_mean) / max(4.0, f.recent_stdev), 0.0, 1.4) / 1.4
        s += 0.16 * ratio

    # 复杂/技术节奏段（tech 块或三连音等非二等分细分）出现定向偏移时补分，
    # 不再把普通高速 1/16 连打一律算成节奏加分。
    is_complex = (f.ctx is not None and (
        f.ctx.coarse == "tech" or _is_complex_subdivision(f.subdivision)
    ))
    if is_complex:
        s += 0.12 * max(magnitude_gate, clamp(bias / 26.0, 0.0, 1.0))
        if magnitude_gate >= 0.5:
            reasons.append("复杂节奏段%s，留意拍点切换" % ("打晚了" if f.recent_mean > 0 else "打早了"))

    # 全局偏移是「整局」层面的证据，权重受控
    glob = abs(profile.get("global_bias", 0.0)) / norm
    if glob >= 8:
        s += 0.08 * clamp(glob / 30.0, 0.0, 1.0)
        reasons.append("整局平均%s %.0fms" % ("偏晚" if profile.get("global_bias", 0) > 0 else "偏早", abs(profile.get("global_bias", 0.0))))

    if not profile.get("runs", {}).get("clustered"):
        s += P_RHYTHM_BG

    if f.is_tail:
        # 长条尾松手偏差与单点按下偏移不是同一套机制，降权避免错挂单点节奏
        s *= 0.35

    return clamp(s, 0.0, 1.0), reasons


def _distraction_signature(f: ErrorFeature) -> tuple[bool, bool, bool, float]:
    """分神的三条"形状"签名：手停下过、偏一下又立刻回正、简单位置孤立漏接后立刻恢复。

    返回（停顿, 断片, 孤立简单漏接, 断片幅度）。
    """
    paused = (not f.is_tail) and f.gap_before_ratio >= 2.5 and f.gap_before >= 900
    jump = 0.0
    norm = max(0.5, f.rate) * f.od_scale
    if f.note.delta is not None and f.baseline_abs > 0:
        jump = abs(abs(f.note.delta) - f.baseline_abs) / norm
    broke = jump >= 40.0 and f.recovery >= 0.7
    easy_miss = (
        (not f.is_tail)
        and f.note.judged(f.mode) == "miss"
        and f.density_pct <= 0.40
        and f.difficulty_pct <= 0.40
        and f.errors_near_1_5s == 0
        and f.recovery >= 0.85
        and not f.jack_collapse
        and not f.late_collapse
    )
    return paused, broke, easy_miss, jump


def _score_distraction(f: ErrorFeature, profile: dict) -> tuple[float, list[str]]:
    """分神：要有"注意力断了一下"的**形状**，而不是"这一击打得不好"。"""
    reasons: list[str] = []
    s = 0.0

    burst_n = f.errors_near_1_5s
    paused, broke, easy_miss, jump = _distraction_signature(f)
    has_signature = paused or broke or easy_miss

    # 停顿 + 成串：这才是"注意力断了一下"的完整形状
    if paused:
        s += 0.20
        s += 0.12 * clamp(burst_n / 3.0, 0.0, 1.0)
        reasons.append("出错前手停了 %.1f 秒（这里本来只隔 %.0fms 一个音）" % (
            f.gap_before / 1000.0, 1000.0 / max(1.0, f.density)))

    if easy_miss:
        s += 0.26
        reasons.append("简单位置孤立漏接，之后立刻恢复正常")

    # 不难的地方却错了，而且同类片段平时不出错 —— 只有在有签名时才算证据
    if f.density_pct <= 0.5 and f.difficulty_pct <= 0.5:
        s += (0.16 if has_signature else 0.05)
        if f.sig_count >= 5 and f.sig_rel <= 1.2:
            s += (0.06 if has_signature else 0.02)
            if has_signature:
                reasons.append("这一处并不难，同类片段平时也基本不出错")

    # 突然偏一下，然后马上回正（本身就是签名）
    if broke:
        s += 0.14 * clamp(jump / 45.0, 0.0, 1.0)
        if jump >= 40 and f.recovery >= 0.7:
            reasons.append("这一击突然偏了 %.0fms，平时离散只有 %.0fms" % (
                abs(f.note.delta), f.baseline_abs))

    # "之后立刻恢复"只在**有断片签名**时才有信息量：孤立的 200 之后大家都会恢复
    if has_signature and burst_n >= 1:
        s += 0.12 * clamp((f.recovery - 0.6) / 0.4, 0.0, 1.0)
        if f.recovery >= 0.9:
            reasons.append("之后 6 个音立刻恢复正常")

    # 离群误差占比高 = 手本身稳、只是偶尔断片（窗口级证据，不要求本击是断片）
    s += 0.12 * clamp((f.out_frac - 0.02) / 0.08, 0.0, 1.0)
    if f.out_frac >= 0.05:
        reasons.append("这一带出现大量「突然偏很远」的单点，手本身是稳的")

    if profile.get("runs", {}).get("clustered"):
        s += 0.04

    if not has_signature:
        s *= P_NO_SIG_PENALTY
    return clamp(s, 0.0, 1.0), reasons


# --------------------------------------------------------------------------- 随机失手


P_SLIP_PRIOR = 0.20   # "随机失手"的先验：真实回放里它是常态，不是例外


def _score_slip(f: ErrorFeature, profile: dict) -> tuple[float, list[str]]:
    """随机失手：三类签名都不成立的**残差**。

    为什么必须有这一类：一次 200 可能只是手抖了一下 —— 没有停顿、没有成簇、
    方向也不固定、难度也不高。把它塞进另外三类里任何一类，都会让那一类的占比虚高
    （实测：不加这一类时，世界第 1 的 99.4% 局有 82% 的失误被判"分神"）。

    打分刻意是"扣分制"：先给先验，再看另外三类有没有签名；谁的签名出现，谁就不再是它。
    """
    reasons: list[str] = []
    ceiling = float(profile.get("ceiling", 0.0) or 0.0)
    calm_density = ceiling <= 0 or f.density < ceiling * 0.85

    norm = max(0.5, f.rate) * f.od_scale
    flaw_rate = float(profile.get("flaw_rate", 0.0) or 0.0)
    s = P_SLIP_PRIOR
    # 孤立：1.5 秒内没有同伴（有同伴就更像某一类系统性问题）
    s += 0.18 * (1.0 - clamp(f.errors_near_1_5s / 2.0, 0.0, 1.0))
    # 幅度：偏得越小越像"手抖一下"；按真实感知时间与 OD 缩放
    mag = (abs(f.note.delta) / norm) if f.note.delta is not None else 60.0
    s += 0.16 * (1.0 - clamp(mag / 80.0, 0.0, 1.0))
    # 不在自己的水位上
    if calm_density:
        s += 0.10
    # 没有停顿
    if f.gap_before_ratio < 2.0:
        s += 0.08
    # 这一带整体是稳的
    s += 0.10 * (1.0 - clamp(f.passage_error_rate / 0.15, 0.0, 1.0))
    # 轻微 200 且全曲极干净时额外保留偶发先验，避免高手局把几颗 200 硬塞进能力墙
    if flaw_rate < 0.02 and f.note.severity_for(f.mode) == 1 and f.severe_near_1_5s == 0:
        s += 0.08

    # 扣减：另外三类的签名出现时，随机失手让位
    paused = (not f.is_tail) and f.gap_before_ratio >= 2.5 and f.gap_before >= 900
    severe_burst = f.errors_near_1_5s >= 2 and (f.severe_near_1_5s >= 1 or flaw_rate >= 0.02)
    if severe_burst or paused:
        s -= 0.20
    if abs(f.recent_mean) / norm >= 12.0 and f.recent_sign_consistency >= 0.70:
        s -= 0.18
    if not calm_density and f.density_bin_err >= 0.12:
        s -= 0.15

    if s >= 0.40:
        reasons.append("似乎是偶发的失误")
    return clamp(s, 0.0, 1.0), reasons


# ---------------------------------------------------------------------------
# 耐力：同一大类连续 6 段之后，失误有没有明显爬升
#
# 老做法把整首按时间三等分，再卡四条固定阈值（后段 ≥12%、≥前段 1.45 倍……）。
# 问题在于三段的键型构成常完全不同：后 1/3 往往就是全曲最难的叠/切，失误本来就该高，
# 四条一起卡的结果是几乎永远不触发。现在改成**在同一类键型内部对照**：
# 连续 6 段（每段约 64 个物件）都是同一个大类时，前 6 段就是"这类写法平时什么水平"
# 的基线，从第 7 段起是"同样的写法、打了一阵之后"，两者才真的可比。
# ---------------------------------------------------------------------------
STAMINA_RUN_BLOCKS = 6             # 先攒够 6 段做基线，第 7 段起才拿来对照
STAMINA_MIN_TEST_NOTES = 40        # 对照组太小时，两个 200 就能把比例翻倍
STAMINA_MIN_TEST_FLAWS = 3
STAMINA_MIN_RISE = 0.02            # "明显提升"：至少多 2 个百分点
STAMINA_MIN_Z = 2.0                # 且两比例检验单侧 z ≥ 2（约 97.5%）
STAMINA_DENSITY_TOLERANCE = 1.25   # 同一大类里密度涨了 25% 以上 → 是变难，不是没体力

# 失误清单里给耐力窗口点名用的短句。
# 整段每一条都挂会刷屏；只挂第一条又会在真的持续下滑时"说一句就没了"。
# 所以按冷却时间重复：同一句提示至少隔 STAMINA_HINT_COOLDOWN_MS 再出现一次。
STAMINA_HINT = "此处开始疑似出现耐力不足导致的失误"
STAMINA_HINT_COOLDOWN_MS = 15000.0

# ±4 秒窗口最多看多少个物件。正常谱面 4 秒里只有几十个（就算 30 音符/秒也只有 120 个），
# 这个上限只在退化谱面（物件全挤在同一时刻）或坏文件上生效：那种图上"每个失误切一次窗口"
# 会退化成 O(n²)，20k 失误实测 37 秒、50k 要几分钟。超限就等距抽样，保住量级、牺牲精度。
PASSAGE_WINDOW_CAP = 512


@dataclass
class _Segment:
    """一段键型（来自 build_blocks 的一块，或按同类音符重新切的窗口）。"""

    category: str
    start_index: int
    end_index: int
    start_time: float
    end_time: float


def _mmss(t: float) -> str:
    sec = max(0, int(t // 1000))
    return "%d:%02d" % (sec // 60, sec % 60)


def _segments_from_blocks(blocks) -> list[_Segment]:
    """分块结果 → 段。一块就是一段，重叠区只用来切点，不会重复计数。"""
    return [
        _Segment(b.category, b.start_index, b.end_index, b.start_time, b.end_time)
        for b in blocks
    ]


def _segments_from_contexts(contexts: list[patterns.NoteContext],
                            size: int = 64) -> list[_Segment]:
    """没有分块结果时的兜底：按"同类连续音符"重新切段。

    只在直接调用 build_profile 的场合用到（正常分析会把 build_blocks 的结果传进来）。
    规则与分块一致：同一大类连续 64 个物件为一段，尾巴不足半段就丢掉。
    """
    segs: list[_Segment] = []
    i = 0
    n = len(contexts)
    while i < n:
        cat = contexts[i].coarse or ""
        if not cat:
            # 没有粗分类的上下文（调用方漏了 assign_coarse）不做耐力判断：
            # 一整张图标成同一类，比不判更容易给出误导结论。
            i += 1
            continue
        j = i
        while j + 1 < n and (contexts[j + 1].coarse or "") == cat:
            j += 1
        k = i
        while j - k + 1 >= size // 2:
            end = min(k + size - 1, j)
            segs.append(_Segment(cat, k, end, contexts[k].time, contexts[end].time))
            k = end + 1
        i = j + 1
    return segs


def _same_category_runs(segments: list[_Segment]) -> list[list[_Segment]]:
    """相邻且同大类的段归成一段连续区间。"""
    runs: list[list[_Segment]] = []
    for seg in segments:
        if runs and runs[-1][-1].category == seg.category:
            runs[-1].append(seg)
        else:
            runs.append([seg])
    return runs


def _window_stats(notes_by_index: dict[int, JudgedNote], lo: int, hi: int,
                  density_of: dict[int, float], mode: str = "v1") -> tuple[int, int, float]:
    """统计一段下标区间里的（音符数, 失误数, 平均密度）。"""
    if hi < lo:
        return 0, 0, 0.0
    n = flaws = 0
    dens_sum = 0.0
    dens_n = 0
    for idx in range(lo, hi + 1):
        note = notes_by_index.get(idx)
        if note is None:
            continue
        n += 1
        if note.is_flaw_for(mode):
            flaws += 1
        d = density_of.get(idx)
        if d is not None:
            dens_sum += d
            dens_n += 1
    return n, flaws, (dens_sum / dens_n if dens_n else 0.0)


def _two_proportion_z(n0: int, f0: int, n1: int, f1: int) -> float:
    """两比例检验的 z（合并方差）。样本不足或没有方差时返回 0。"""
    if n0 <= 0 or n1 <= 0:
        return 0.0
    p0 = f0 / n0
    p1 = f1 / n1
    pooled = (f0 + f1) / (n0 + n1)
    se = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n0 + 1.0 / n1))
    if se <= 1e-9:
        return 0.0
    return (p1 - p0) / se


def _stamina_candidate(run: list[_Segment], notes_by_index: dict[int, JudgedNote],
                       density_of: dict[int, float], mode: str = "v1") -> dict | None:
    """一条同类长段能不能构成"耐力下降"的证据；不成立时返回 None。

    前 STAMINA_RUN_BLOCKS 段是基线（这类写法平时什么水平），从第 7 段起是对照组。
    四条判据缺一不可，任何一条不满足就当作"没有证据"，而不是"证据弱"。
    """
    if len(run) <= STAMINA_RUN_BLOCKS or run[0].category == "calm":
        return None
    split = run[STAMINA_RUN_BLOCKS].start_index
    n0, f0, d0 = _window_stats(notes_by_index, run[0].start_index, split - 1, density_of, mode)
    n1, f1, d1 = _window_stats(notes_by_index, split, run[-1].end_index, density_of, mode)
    if n0 <= 0 or n1 < STAMINA_MIN_TEST_NOTES or f1 < STAMINA_MIN_TEST_FLAWS:
        return None
    p0 = f0 / n0
    p1 = f1 / n1
    rise = p1 - p0
    if rise < STAMINA_MIN_RISE:
        return None
    # 同一大类里密度明显上升 → 是这一段变难了，不是体力问题
    if d0 > 0 and d1 > d0 * STAMINA_DENSITY_TOLERANCE:
        return None
    z = _two_proportion_z(n0, f0, n1, f1)
    if z < STAMINA_MIN_Z:
        return None
    return {
        "drop": True,
        "lateFrom": run[STAMINA_RUN_BLOCKS].start_time,
        "category": run[0].category,
        "label": patterns.CATEGORY_LABEL.get(run[0].category, run[0].category),
        "fromTime": run[0].start_time,
        "toTime": run[-1].end_time,
        "baseNotes": n0, "baseFlaws": f0, "baseRate": round(p0, 3),
        "baseDensity": round(d0, 1),
        "testNotes": n1, "testFlaws": f1, "testRate": round(p1, 3),
        "testDensity": round(d1, 1),
        "rise": round(rise, 3), "z": round(z, 2), "blocks": len(run),
    }


def _stamina_profile(
    notes: list[JudgedNote],
    segments: list[_Segment],
    density_of: dict[int, float],
    mode: str = "v1",
) -> dict:
    """耐力：在**同一种键型**的长段里，看后半程失误有没有明显高于前半程。

    判据都在 _stamina_candidate 里（段数、样本量、涨幅与显著性、密度不变）。
    多条长段都满足时取 z 最大的那条当主证据，"过渡"段不参与（低密度段的失误更像走神）；
    其余成立的长段放进 others —— 报告里只写一段会让人以为只有那一处，
    实际上同样的写法可能在图里出现好几次。
    """
    empty = {
        # lateFrom 用 None 表示"没有这个窗口"。不能写 inf：那个值会一路进 JSON，
        # 浏览器按标准 JSON 解析会报错（Python 自己读得回来，所以后端看不出来）。
        "drop": False, "lateFrom": None, "category": "", "label": "",
        "fromTime": 0.0, "toTime": 0.0,
        "baseNotes": 0, "baseFlaws": 0, "baseRate": 0.0, "baseDensity": 0.0,
        "testNotes": 0, "testFlaws": 0, "testRate": 0.0, "testDensity": 0.0,
        "rise": 0.0, "z": 0.0, "blocks": 0, "reason": "", "others": [],
    }
    if not notes or not segments:
        return empty

    by_index = {}
    for n in notes:
        # 耐力按谱面分块计物件，取同一长条中较差的单位，避免尾判覆盖头漏。
        prev = by_index.get(n.obj_index)
        if prev is None or n.severity_for(mode) > prev.severity_for(mode):
            by_index[n.obj_index] = n
    cands: list[dict] = []
    for run in _same_category_runs(segments):
        cand = _stamina_candidate(run, by_index, density_of, mode)
        if cand is not None:
            cands.append(cand)

    if not cands:
        return empty
    best = max(cands, key=lambda c: c["z"])
    # 其他成立的长段按时间排，报告里要把它们全列出来（只写主证据会漏掉别处）
    best["windows"] = [
        {
            "lateFrom": c["lateFrom"],
            "toTime": c["toTime"],
            "category": c["category"],
        }
        for c in sorted(cands, key=lambda c: c["fromTime"])
    ]
    best["others"] = [
        {
            "fromTime": c["fromTime"],
            "toTime": c["toTime"],
            "blocks": c["blocks"],
            "label": c["label"],
            "baseRate": c["baseRate"],
            "testRate": c["testRate"],
        }
        for c in sorted(cands, key=lambda c: c["fromTime"])
        if c is not best
    ]
    best["reason"] = (
        "%s 起连续 %d 段都是「%s」：前 %d 段的失误率是 %.0f%%，之后升到 %.0f%%"
        "（多 %.0f 个百分点，同期密度 %.1f → %.1f 没有明显上升），是耐力撑不住了"
        % (_mmss(best["fromTime"]), best["blocks"], best["label"], STAMINA_RUN_BLOCKS,
           best["baseRate"] * 100, best["testRate"] * 100, best["rise"] * 100,
           best["baseDensity"], best["testDensity"])
    )
    return best


def build_profile(match: MatchResult, contexts: list[patterns.NoteContext],
                  blocks: list | None = None, mode: str = "v1") -> dict:
    notes = match.notes
    deltas = match.deltas(mode)
    bits_severe = [1 if n.is_error_for(mode) else 0 for n in notes]
    runs = runs_test(bits_severe)

    samples: list[tuple[float, bool]] = []
    by_obj = {c.index: c for c in contexts}
    for n in notes:
        c = by_obj.get(n.obj_index)
        if c is not None:
            samples.append((c.density_1s, n.is_flaw_for(mode)))
    prof = density_error_profile(samples, n_bins=6)
    trend = trend_significance(prof)
    density_bins = [
        {
            "low": round(b.low, 2),
            "high": round(b.high, 2),
            "count": b.count,
            "errors": b.errors,
            "errorRate": round(b.error_rate, 3),
        }
        for b in prof
    ]
    # 耐力：同一大类连续 6 段之后，失误有没有明显爬升（判据见 _stamina_profile）。
    # 分段优先用 build_blocks 的结果；直接调 build_profile 时按同类音符兜底重切。
    segments = _segments_from_blocks(blocks) if blocks else _segments_from_contexts(contexts)
    stamina = _stamina_profile(notes, segments, {c.index: c.density_1s for c in contexts}, mode)

    # 本图掉准分界：只有在真正出现失误率跃升的密度档时才设值；
    # 整局都很稳、没有任何一档掉准时给 0（表示"本图未触及瓶颈"），不再强行填最高桶上界。
    ceiling = 0.0
    usable = [b for b in prof if b.count >= 10]
    if len(usable) >= 3:
        base = usable[0].error_rate
        for i, b in enumerate(usable):
            if (i > 0
                    and b.errors >= 4
                    and b.error_rate > max(0.08, base * 2.5)
                    and (b.error_rate - base) >= 0.03):
                ceiling = usable[i - 1].high
                break

    return {
        "ceiling": ceiling,
        "global_bias": median(deltas) if deltas else 0.0,
        "global_ur": stdev(deltas) * 10 if deltas else 0.0,
        "flaw_rate": (sum(1 for n in notes if n.is_flaw_for(mode)) / len(notes)) if notes else 0.0,
        "severe_rate": (sum(bits_severe) / len(notes)) if notes else 0.0,
        "runs": runs.as_dict(),
        "density_profile": density_bins,
        "stamina": stamina,
        "trend": trend,
    }


def _decide(f: ErrorFeature, profile: dict) -> Attribution:
    """给一条失误定类别：四类各自打分 → 互相制衡 → 归一成概率与置信度。"""
    a_s, a_r = _score_ability(f, profile)
    b_s, b_r = _score_rhythm(f, profile)
    c_s, c_r = _score_distraction(f, profile)
    d_s, d_r = _score_slip(f, profile)

    # 「能力崩盘」的两个指纹（同列链后半程崩 / 连续偏晚后漏）一旦成立：
    #   * 分神的分数减半 —— 成串崩掉时"这一下是断片"的解释力下降；
    #   * 能力分抬到不低于 0.45 的地板（用户要求这两种表现**优先判能力**）。
    #
    # 但**不能无条件压节奏**：整局稳定偏早/偏晚的人，纵连末端爆 200 也是同一个
    # 偏移造成的。节奏分已经很高（>=0.6）时说明整局方向一致，那才是主因，
    # 这时只抬能力、不压节奏——否则 0.85 的节奏证据会被腰斩成 0.42。
    if f.jack_collapse or f.late_collapse:
        if b_s < 0.6:
            b_s *= 0.5
        c_s *= 0.5
        d_s *= 0.3
        a_s = max(a_s, 0.45)

    # 顺序很关键（研究结论）：如果"难"已经能解释这一处，那么"断片"证据的可信度要打折，
    # 否则异方差会被误当成"手突然抖了一下"。
    ability_gate = clamp((a_s - 0.35) / 0.40, 0.0, 1.0)
    c_s = c_s * (1.0 - 0.45 * ability_gate)

    scores = {"ability": a_s, "rhythm": b_s, "distraction": c_s, "slip": d_s}
    floor = 0.04
    weights = {k: v + floor for k, v in scores.items()}
    total = sum(weights.values())
    probs = {k: v / total for k, v in weights.items()}
    ordered = sorted(probs.items(), key=lambda kv: -kv[1])
    best_k, best_p = ordered[0]
    second_p = ordered[1][1]
    # 置信度：既要领先足够多，也要自身有绝对证据量。
    # 四类之后每类的先验上限降到 0.8 左右，系数相应上调一点，避免整体"看起来都没把握"。
    margin = best_p - second_p
    confidence = clamp(margin * 1.8 + best_p * 0.62, 0.05, 0.97)

    reasons_all = {"ability": a_r, "rhythm": b_r, "distraction": c_r, "slip": d_r}
    # 次要成因只报"另一类成因"，不把"随机失手"当次要成因（它不是一种成因）
    runners = [(k, v) for k, v in ordered[1:] if k != "slip"] or [ordered[1]]
    secondary = runners[0][0] if runners[0][1] >= 0.26 and best_p < 0.62 and best_k != "slip" else None
    return Attribution(
        note=f.note,
        category=best_k,
        scores=probs,
        confidence=confidence,
        reasons=reasons_all[best_k][:3],
        secondary=secondary,
    )


def _in_stamina_window(stamina: dict | None, t: float, coarse: str = "") -> bool:
    """判断时刻 t（及所属键型大类）是否落在某个已成立的耐力下降区间内。"""
    st = stamina or {}
    if not st.get("drop"):
        return False
    windows = st.get("windows")
    if windows:
        for w in windows:
            lo = w.get("lateFrom")
            hi = w.get("toTime")
            if lo is None or t < lo:
                continue
            if hi is not None and t > hi:
                continue
            w_cat = w.get("category") or ""
            if w_cat and coarse and coarse != w_cat:
                continue
            return True
        return False
    # 兼容直接构造局部 stamina 字典的单元测试（只提供 drop + lateFrom）
    lo = st.get("lateFrom")
    if lo is None or t < lo:
        return False
    hi = st.get("toTime")
    if hi is not None and t > hi:
        return False
    return True


def is_stamina_hint(stamina: dict | None, obj_index: int) -> bool:
    """这一条失误该不该带耐力提示（判断见 _mark_stamina_hints）。"""
    return obj_index in ((stamina or {}).get("hintIndexes") or ())


def _mark_stamina_hints(profile: dict, feats: list) -> None:
    """挑出耐力窗口里该带提示的失误，按冷却时间间隔重复。

    只在第一条上挂一次的话，后段继续掉也看不出来；每条都挂又会一屏刷十几次。
    折中成"同一句提示 15 秒内不重复"：第一条一定出现，之后每过 15 秒再提醒一次，
    且严格限定在耐力下降区间内。
    """
    st = profile.get("stamina") or {}
    late = st.get("lateFrom")
    if not (st.get("drop") and late is not None):
        return
    picked: list[int] = []
    last: float | None = None
    for f in feats:                      # feats 按物件时间升序
        t = f.note.note_time
        ctx = getattr(f, "ctx", None)
        coarse = getattr(ctx, "coarse", "") if ctx is not None else ""
        if not _in_stamina_window(st, t, coarse):
            continue
        if last is None or t - last >= STAMINA_HINT_COOLDOWN_MS:
            picked.append(f.note.obj_index)
            last = t
    st["hintIndexes"] = picked


def classify_all(match: MatchResult, contexts: list[patterns.NoteContext],
                 blocks: list | None = None, mode: str = "v1", rate: float = 1.0) -> tuple[list[Attribution], dict]:
    profile = build_profile(match, contexts, blocks, mode)
    profile["global_ur"] /= rate or 1.0
    feats = build_features(match, contexts, profile.get("density_profile", []), mode, rate=rate)
    _mark_stamina_hints(profile, feats)
    out = [_decide(f, profile) for f in feats]
    return out, summarize(out, profile)


def summarize(atts: list[Attribution], profile: dict) -> dict:
    counts = {"ability": 0, "rhythm": 0, "distraction": 0, "slip": 0}
    conf_sum = {"ability": 0.0, "rhythm": 0.0, "distraction": 0.0, "slip": 0.0}
    for a in atts:
        counts[a.category] = counts.get(a.category, 0) + 1
        conf_sum[a.category] += a.confidence
    total = max(1, len(atts))
    return {
        "total": len(atts),
        "counts": counts,
        "share": {k: round(v / total, 3) for k, v in counts.items()},
        "avgConfidence": {k: round(conf_sum[k] / counts[k], 2) if counts[k] else 0.0 for k in counts},
        "profile": profile,
    }
