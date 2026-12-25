# Roxy 与 Azusa 段位算法调研

> 调研日期：2026-10-21。只收集资料与评估接入成本，没有改动代码。
> 数据来源：`LeoBlackMT/osumania_map_analyser`（MIT）的算法文档与源码、
> `LeoBlackMT/VSRG-DanEstimation-Benchmark` 的公开结果 CSV。

## 结论摘要

- **Azusa 值得接**：4K RC 专用，融合 Daniel 与 Sunny，覆盖范围比 Roxy 宽，
  同子集 258 张上 MAE 0.277、Exact 58.5%，明显好于当前 Sunny 的 0.560 / 31.8%。
- **Roxy 更准但范围窄**：只覆盖 numeric 11~17（Alpha ~ Emik Zeta high），
  同子集 MAE 0.226、Exact 70.5%；低于 11 或高于 17 必须回退 Azusa。
- **两者都不支持 LN**：LN 占比 > 18% 直接拒绝，面图仍然要用现在的 Sunny LN 标尺。
- **移植是纯 JS**：新增约 140 KB，MIT 许可，浏览器端就能跑，不需要 Python 依赖。
  当前 vendor 里的 Sunny 与上游最新是同一份（33,937 字节），可以直接复用。
- **建议顺序**：先接 Azusa（RC 图替换 Sunny 查表），验证稳定后再把 Roxy 作为
  高难区的第二层；LN 图与低难图保持现有 Sunny。

## 一、四个算法的关系

```
Sunny（星数，全键型）
  └─ Daniel（4K RC，Sunny 的改进版）
       └─ Azusa（4K RC，Daniel + Sunny 的融合与校准）
            └─ Roxy（4K RC 11~17，7 维结构 + Azusa/Daniel 的 Ridge 元模型）
                 └─ Mixed（按谱面特征路由到上面几个，含 LN 回退）
```

| 算法 | 作者 | 版本 | 输入 | 输出 | 覆盖 | 依赖 |
|---|---|---|---|---|---|---|
| Sunny | [Crz]sunnyxxy | commit `b6c1d89` | `.osu` 文本 | 星级、lnRatio | 全键型 | 无 |
| Daniel | TheBagelOfMan | v1.1 | `.osu` 文本 | 星级、numeric | 4K RC | Sunny |
| Azusa | LeoBlackMT | v2.1.0 | `.osu` 文本 | numeric、RC 标签、star | 4K RC（LN ≤18%） | Sunny + Daniel |
| Roxy | LeoBlackMT | v2.1.0 | `.osu` 文本 | numeric、RC 标签 | 4K RC，numeric 11~17 | Sunny + Daniel + Azusa |

Sunny 的 `star` 是星数；Daniel/Azusa/Roxy 的 `numericDifficulty` 是 RC 数值难度
（1~10 对应 Reform 1~10，11~20 对应 Alpha ~ Kappa），比星数更适合直接映射段位。

## 二、Azusa

### 2.1 流程

```
解析 → 每音符难度曲线 → 主数值 → 与 Daniel/Sunny 融合 → 双层校准 → 参考修正
```

每音符先算 5 个技能输入：

| 输入 | 公式 |
|---|---|
| stream | `(170 / (dtAny + 30))^1.07` |
| handStream | `(185 / (dtHand + 42))^1.08` |
| jack | `(190 / (dtSame + 35))^1.16` |
| speedInput | `0.60·stream + 0.30·handStream + 0.10·jack` |
| staminaInput | `0.48·(d500/11) + 0.27·(d250/15) + 0.25·stream` |

5 个技能各用 4 个衰减窗（140/280/560/980 ms，权重 0.34/0.30/0.22/0.14）累积，
再用幂均值（p=2.15）合成局部难度。全局聚合用 q97/q90/q75/q50/前 4% 均值/幂均值：

```
raw    = 0.52·peak + 0.26·sustain + 0.10·density + 0.08·mid + 0.04·length
scaled = 0.82 + 0.43·raw
```

再做 chordjack、中速、anchor 三项结构修正，得到 `rawNumericDifficulty`。

### 2.2 与 Daniel / Sunny 的融合

按参考值的水平分低/高两段门控：

```
lowGateSource = daniel ?? sunny ?? primary
lowGate  = clamp((9.61 - lowGateSource) / 4.94, 0, 1)
highGate = 1 - lowGate

lowBase  = -8.317 + 1.536·sunny + 0.011·primary + 0.049·daniel + ...
highBase = 0.809·daniel + 0.057·primary + 0.165·sunny + 0.183 + ...
value    = lowBase·lowGate + (highBase + lowLift)·highGate
```

低难主要由 Sunny 撑住，高难主要由 Daniel 撑住，Azusa 自己的结构分做修正。

### 2.3 校准与输出

- 分块校准：低段 17 块（1.92~9.83 → RC 1.0~10.3），高段 43 块（11.43~27.0 → RC 10.4~20.0）。
- 84 点保序回归（PAVA，526 样本）+ 19 项曲线间隙残差（±1.2）。
- 中高区间再按 Daniel/Sunny 做参考修正（±1.2）。
- 可选马拉松时长修正：>300 秒、技能平衡、numeric <16 时最多降 0.5。

输出：

```js
{
  star: 3.4 + 0.38 * finalNumeric,
  numericDifficulty: finalNumeric,   // 2 位小数
  estDiff: numericToRcLabel(finalNumeric), // 如 "Gamma mid/high"
  lnRatio, columnCount,
  rawNumericDifficulty, debug
}
```

### 2.4 适用范围（重要）

Azusa 不是"全难度全键型"的通用估计器，它的适用范围比 Sunny 窄得多：

| 维度 | 支持 | 不支持 / 回退 |
|---|---|---|
| 键数 | 4K | 5K/6K/7K/10K 直接拒绝（`UnsupportedKeys`） |
| 谱面类型 | RC（常规键型） | LN 占比 >18% 拒绝（`UnsupportedLN`）；15~18% 的过渡图没有单独验证过精度 |
| 长度 | ≥80 个 tap | 更短的图拒绝（`TooShort`） |
| 难度 | numeric −2~20（Intro ~ Kappa） | 超出范围会被 clamp，不保证精度 |
| 输出 | numeric、RC 标签、star | 不输出 LN 段位 |

它在低难（约 numeric <9.6）主要由 Sunny 撑住，高难主要由 Daniel 撑住，
自己的结构分做修正；所以准确度依赖这两个参考算法，在 Alpha~Eta 区间尤其明显。
benchmark 里 Azusa 的有效样本 467/776，被拒绝的 102 行全部是 LN 行。

与 Sunny 的关系：Sunny 覆盖全部键型与 RC/LN 两侧，Azusa 只覆盖 4K RC。
本项目里 Azusa 只用于 RC 图的段位替换，面图仍然走 Sunny 的 LN 标尺。

### 2.5 限制

- 只支持 4K；非 mania、非 4K 直接报错。
- LN 占比 > 18% 拒绝（`UnsupportedLN`）；少于 80 个音符拒绝（`TooShort`）。
- 这是 RC 模型，长条图不要用。
- 在 Alpha~Eta（11~17）高度依赖 Daniel/Sunny 的准确度。

## 三、Roxy

### 3.1 两层结构

第一层是 7 个结构维度的应变模型，第二层是 Ridge 线性元模型
（不是 GBDT；英文文档明确说早期的树模型因边界跳变被换掉了）。

7 个维度：Speed、Jack、Hand Stream、Chord、Chordjack、Tech、Stamina。
每个维度产出 burst/sustain 两条应变流，按不同 tau 衰减；另有一条 course 长程流。

局部原始应变：

```
localRaw = 0.22·speed + 0.18·hand + 0.16·jack + 0.16·chordjack
         + 0.12·tech + 0.11·stamina + 0.05·course
```

每条流聚合：

```
A = 0.30·q97 + 0.22·q90 + 0.18·tailMeanTop4% + 0.15·q75
  + 0.10·powerMean(p=2.4) + 0.05·q50
```

再加 400ms 段峰值聚合（0.8/0.2 混合）、8 类结构校正、等渗映射，得到结构 numeric。

### 3.2 元模型

- 111 个特征：Azusa/Daniel/Roxy 的预测、成对差值、7 条流的聚合统计、
  结构校正项、全局统计（NPS、chordRate、overlapRate、rotationRate 等）。
- 标准化 Ridge 线性模型，`lambda=2.0`，在 0.5 段位网格上拟合。
- 训练子集：11~17 加 >=17 带，避免 17 边界下冲。
- 系数与均值/方差全部内嵌在 `roxyMetaModel.generated.js`，**不需要训练**。
- `corr_lowCj` 有一处推理侧夹紧补丁（训练集该特征几乎无方差，触发时会外推）；
  这是已知补丁，不是我们要解决的问题。

### 3.3 融合与后处理

```
fused = finalNumeric + (Azusa - finalNumeric) * 0.4
```

即最终结果 60% Roxy、40% Azusa，用来降方差。另有：

- OD override：只有显式传 OD 时才修正，基准 OD9 中立。
- 高参照结构地板：Azusa ≥17、NPS ≥25、chordRate ≥0.70 时抬高下限。
- 参照差残差：±0.10。
- 马拉松时长修正：同 Azusa，最多降 0.5。

### 3.4 限制

- 只支持 4K RC，LN >18% 拒绝，<80 音符拒绝。
- 只在 numeric 11~17 有效：低于 11 返回 `< Alpha Low`，高于 17 返回
  `> Emik Zeta high`，`numericDifficulty` 为 null。
- 低难与超高难必须回退 Azusa/Sunny。
- 计算链最长：Sunny + Daniel + Azusa + Roxy，耗时约为单跑 Sunny 的 3~4 倍。

## 四、Benchmark 数据

数据集 `VSRG-DanEstimation-Benchmark`：776 行，人工标注段位，
pattern 分布 course 34 / jack 221 / ln 102 / speed 177 / stamina 131 / tech 111，
expected 1.0~18.3，中位 13.6。**偏难，不是全难度均匀采样。**

### 4.1 全量有效样本（各算法自己的覆盖）

| 算法 | 有效 n | MAE | Bias | Exact | Close(≤0.5) | P90 |
|---|---:|---:|---:|---:|---:|---:|
| Sunny | 329 | 0.623 | +0.539 | 31.6% | 52.3% | 1.40 |
| Daniel | 398 | 0.451 | −0.338 | 27.4% | 60.3% | 0.82 |
| Azusa | 467 | 0.315 | +0.039 | 53.5% | 83.5% | 0.68 |
| Roxy | 387 | 0.227 | +0.016 | 68.2% | 92.0% | 0.47 |
| Mixed | 541 | 0.418 | +0.172 | 56.0% | 77.8% | 1.04 |

> Exact 按 |Δ| ≤ 0.25 统计（0.5 段位格的一半），与网页口径可能略有差异。
> Azusa 拒绝 102 行 LN；Roxy 额外拒绝 141 行边界样本；Daniel 拒绝 122 行边界样本。

### 4.2 同一批 258 张（四者都有值）

pattern：jack 145 / stamina 68 / speed 34 / tech 11；expected 10.0~16.6，中位 14.4。

| 算法 | MAE | Bias | Exact |
|---|---:|---:|---:|
| Sunny | 0.560 | +0.543 | 31.8% |
| Daniel | 0.441 | −0.319 | 28.3% |
| Azusa | 0.277 | +0.012 | 58.5% |
| Roxy | 0.226 | +0.014 | 70.5% |

这组数字最能说明问题：同一批高难 RC 图上，Roxy 的 Exact 是 Sunny 的两倍多，
且几乎没有系统性偏差（Sunny 偏高估 +0.54，Daniel 偏低估 −0.32）。

### 4.3 Roxy 按难度分段

| expected 区间 | n | MAE |
|---|---:|---:|
| <11 | 8 | 0.700 |
| 11~14 | 131 | 0.240 |
| 14~17 | 245 | 0.201 |
| ≥17 | 3 | 0.543 |

低难和超高难样本太少，不能据此下结论；这也正好对应它的设计边界。

### 4.4 分键型（全量有效样本的 MAE）

| 算法 | jack | speed | stamina | tech | course | ln |
|---|---:|---:|---:|---:|---:|---:|
| Sunny | 0.61 | 0.65 | 0.57 | 0.61 | — | 0.64 |
| Daniel | 0.48 | 0.40 | 0.42 | 0.57 | 0.68 | — |
| Azusa | 0.34 | 0.34 | 0.28 | 0.33 | 0.48 | — |
| Roxy | 0.24 | 0.25 | 0.22 | 0.23 | 0.40 | — |
| Mixed | 0.28 | 0.29 | 0.27 | 0.28 | 0.47 | 1.23 |

Roxy 在四类 RC 键型上都明显领先；Mixed 的短板是 LN（1.23），因为它对 LN 也做了估算。

## 五、移植到本项目的成本

### 5.1 现有 vendor

`app/web/vendor/mma` 已经原样复制了 MMA 的：

```
parser/osuFileParser.js           9.9 KB
parser/noteColumn.js
rework/sunnyAlgorithm.js         33.9 KB  ← 与上游最新完全一致
rework/sunnyWindowAlgorithm.js   47.3 KB
rework/reworkMathCore.js          9.2 KB
estimator/reworkEstimatorUtils.js 5.2 KB
estimator/intervals/*             段位标尺
LICENSE                           MIT
```

`app/web/js/estimator.js` 已经封装了 Sunny + LN + `estDiff2` 的调用，
是接入 Azusa/Roxy 的天然入口。

### 5.2 需要新增的文件

Azusa 链路：

| 文件 | 大小 | 说明 |
|---|---:|---|
| `rework/danielAlgorithm.js` | 20.0 KB | Daniel 的 JS 移植 |
| `estimator/danielEstimator.js` | 1.8 KB | Daniel 包装（非 4K 回退 Sunny） |
| `estimator/sunnyEstimator.js` | 1.1 KB | Sunny 包装 |
| `estimator/azusaEstimator.js` | 34.4 KB | Azusa 主算法 |
| `estimator/rcDifficultyFormat.js` | 3.4 KB | numeric ↔ RC 标签 |
| `estimator/marathonCorrection.js` | 7.8 KB | 马拉松修正（可选） |
| 小计 | **68.5 KB** | |

Roxy 再加：

| 文件 | 大小 |
|---|---:|
| `estimator/roxyEstimator.js` | 62.8 KB |
| `estimator/roxyMetaModel.generated.js` | 9.8 KB |
| 小计 | **72.6 KB** |

全部新增约 **141 KB**，相对当前 181 KB 的 vendor 是 +78%。
打包体积增加可以忽略（zip 20 MB 量级）。

### 5.3 调用方式

三者都是纯 ES module，导出 `run*EstimatorFromText(osuText, options, parsed)`，
可以在浏览器直接 import：

```js
import { runAzusaEstimatorFromText } from "../vendor/mma/estimator/azusaEstimator.js";

const azusa = runAzusaEstimatorFromText(text, { speedRate: rate }, parsed);
// → { estDiff, numericDifficulty, star, lnRatio, columnCount, debug }
```

Roxy 会内部调用 Azusa/Daniel/Sunny，也可以通过 `precomputedSunnyResult` /
`precomputedDanielResult` 避免重复计算。

### 5.4 许可

- MMA 仓库：MIT，保留 `LICENSE` 与版权声明即可。
- Daniel：MIT。
- Sunny：当前 vendor 已按 MMA 的 MIT 副本使用，新增文件不改变这一点。
- benchmark 数据：代码/文档 MIT，但 `samples/` 的谱面版权归原作者，不能随包分发。

## 六、接入方案

### 方案 A：只接 Azusa（推荐先做）

- 4K RC 且 LN ≤18% 时，用 Azusa 的 `numericDifficulty` 与 `estDiff`；
- LN 图、非 4K、解析失败时回退现有 Sunny + `estDiff2`；
- 页面段位卡片显示「Azusa」或「Sunny」来源，避免两个口径混在一起；
- 预期收益：同子集 Exact 31.8% → 58.5%，MAE 0.560 → 0.277。

### 方案 B：Azusa + Roxy（高难第二层）

- 先跑 Azusa；当 `numericDifficulty` 在 11~17 且非 LN 时，再跑 Roxy；
- 最终显示 Roxy，但保留 Azusa 作为对照（悬浮说明）；
- 11 以下用 Azusa，17 以上用 Azusa/Daniel，边界明确回退；
- 预期收益：11~17 区间 Exact 再提升到约 70%，代价是前端多 3 个算法的计算。

### 方案 C：只做对比展示

- 不动现有段位，只在「关于」或调试页提供三算法并排结果；
- 适合先观察自己的谱面库上哪个算法更符合实际，再决定替换；
- 成本最低，但用户看不到收益。

**建议顺序**：A → 观察一周 → B。不要一上来就替换 LN 段位。

## 七、风险与待确认

1. **只覆盖 4K RC**：项目现在 4K 全键型（RC + LN），Azusa/Roxy 不能替代 LN 标尺。
   LN 图必须保留 Sunny。
2. **Roxy 的边界**：<11 返回 `< Alpha Low`，>17 返回 `> Emik Zeta high`，
   不能直接当段位显示，必须回退。
3. **benchmark 偏难**：同子集中位 14.4，低难样本极少；如果主人的谱面库以低难为主，
   收益可能没有表格里那么大。
4. **性能**：Roxy 链式调用三个算法，前端耗时约为 Sunny 的 3~4 倍；
   当前是分析完成后异步算一次，应该还能接受，但要在真实长图上测。
5. **版本锁定**：算法仍在更新（v2.1.0），`roxyMetaModel.generated.js` 与
   `rcDifficultyFormat.js` 需要整目录覆盖，不能只改一半。
6. **口径差异**：当前页面显示的是 Sunny 星数查表，Azusa/Roxy 是 numeric 映射；
   同一个段位标签背后的数值含义不同，切换时要在 UI 上标明来源。
7. **中文 README 与英文文档不一致**：中文写 Roxy 用 GBDT，英文文档明确是 Ridge；
   以实现和英文文档为准（`roxyMetaModel.generated.js` 是线性模型）。

## 八、参考

- MMA 仓库：https://github.com/LeoBlackMT/osumania_map_analyser
- Azusa 文档：`docs/azusa_algorithm.md`
- Roxy 文档：`docs/roxy_algorithm.md`
- Benchmark：https://github.com/LeoBlackMT/VSRG-DanEstimation-Benchmark
- 在线结果：https://benchmark.leoblack.top/
- Daniel：https://github.com/TheBagelOfMan/Daniel
- Sunny Rework：https://github.com/sunnyxxy/Star-Rating-Rebirth
