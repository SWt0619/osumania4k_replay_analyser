/* 纯渲染层：把分析数据写进 DOM。不做网络、不做状态管理。 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const CATS = {
    ability: { label: "超出能力范围", short: "能力", color: "var(--cat-ability)", cssVar: "--cat-ability", hex: "#ff9955" },
    rhythm: { label: "节奏感弱", short: "节奏", color: "var(--cat-rhythm)", cssVar: "--cat-rhythm", hex: "#55ccff" },
    distraction: { label: "分神", short: "分神", color: "var(--cat-distraction)", cssVar: "--cat-distraction", hex: "#c888ff" },
    // 第四类：三类签名都不成立的孤立小失误。放在最后 —— 图例顺序即"从最该管到最不用管"
    slip: { label: "随机失手", short: "失手", color: "var(--cat-slip)", cssVar: "--cat-slip", hex: "#948aa8" },
  };

  // 画 canvas（甜甜圈）用的实色：优先读当前主题的 CSS 变量，
  // 读不到（测试桩 / 老浏览器）才退回写死的默认色。
  function catHex(key) {
    const c = CATS[key];
    if (!c) return "#999";
    try {
      const v = getComputedStyle(document.documentElement).getPropertyValue(c.cssVar).trim();
      if (v) return v;
    } catch (e) { /* ignore */ }
    return c.hex;
  }

  // canvas 模块的配色。图表和播放器只能在绘制那一刻读 CSS 变量，所以这里每次现读、不缓存。
  // 在线页（main.js）与单文件报告（offline.js）共用这一份：两边各写一套键名时，
  // 改了一边忘了另一边，表现就是"在线页颜色对、导出的报告颜色不对"。
  function readTheme() {
    let cs = null;
    try { cs = getComputedStyle(document.documentElement); } catch (e) { cs = null; }
    const pick = (name, fallback) => {
      if (!cs) return fallback;
      try {
        return (cs.getPropertyValue(name) || "").trim() || fallback;
      } catch (e) {
        return fallback;
      }
    };
    return {
      text: pick("--text", "#f6f1f6"),
      dim: pick("--dim", "#bcaec4"),
      // 网格线跟描边走，不写死白色：面板底色一旦调浅，白网格会直接隐形
      grid: pick("--stroke", "rgba(255,204,230,0.11)"),
      accent: pick("--accent", "#ff66aa"),
      accent2: pick("--accent-2", "#66ccff"),
      warn: pick("--warn", "#ffbb44"),
      ability: pick("--cat-ability", "#ff9955"),
      rhythm: pick("--cat-rhythm", "#55ccff"),
      distraction: pick("--cat-distraction", "#c888ff"),
      j50: pick("--j-50", "#c077ff"),
      miss: pick("--j-miss", "#ff4d6d"),
      laneBg: pick("--lane-bg", "rgba(10,8,13,0.96)"),
      laneLine: pick("--lane-line", "rgba(255,255,255,0.13)"),
      donutTrack: pick("--donut-track", "rgba(255,255,255,0.08)"),
      bg: "transparent",
    };
  }

  // 时间轴上「此刻」的 v1 准确率：取当前时间所在那一小段的 accV1（老数据退回 acc）。
  // 主页面与单文件报告共用一份，免得两边各算一套、显示两个数。
  function accAt(timeline, ms) {
    const bk = (timeline && timeline.buckets) || [];
    if (!bk.length) return null;
    let lo = 0;
    let hi = bk.length - 1;
    let ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (bk[mid].t <= ms) {
        ans = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (ans < 0) ans = 0;
    const b = bk[ans];
    const v = (b.accV1 !== undefined && b.accV1 !== null) ? b.accV1 : b.acc;
    return typeof v === "number" ? v : null;
  }

  // ---------------------------------------------------------------- 格式化
  function pad(n) {
    return n < 10 ? "0" + n : "" + n;
  }

  function fmtTime(ms) {
    if (ms === null || ms === undefined || isNaN(ms)) return "—";
    const total = Math.max(0, Math.round(ms / 1000));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return m + ":" + pad(s);
  }

  // 带毫秒的时间戳（失误清单用）：统一先对毫秒取整再拆秒与毫秒，
  // 避免 fmtTime 四舍五入导致 .500~.999 全部多算一秒（或出现 .1000）。
  function fmtTimeMs(ms) {
    if (ms === null || ms === undefined || isNaN(ms)) return "—";
    const rounded = Math.max(0, Math.round(Number(ms)));
    const sec = Math.floor(rounded / 1000);
    const rem = rounded % 1000;
    return Math.floor(sec / 60) + ":" + pad(sec % 60) + "." + String(rem).padStart(3, "0");
  }

  function fmtSigned(v, digits) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    const d = digits === undefined ? 1 : digits;
    return (v >= 0 ? "+" : "") + Number(v).toFixed(d);
  }

  function fmtInt(v) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    return Number(v).toLocaleString("en-US");
  }

  function fmtPct(v, digits) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    return Number(v).toFixed(digits === undefined ? 2 : digits) + "%";
  }

  function clearNode(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function el(tag, className, text) {
    const n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }

  // ---------------------------------------------------------------- 顶栏 / 空状态
  function renderTrack(data) {
    const bm = data.beatmap || {};
    const rp = data.replay || {};
    $("trackTitle").textContent = bm.artist + " - " + bm.title + "  [" + bm.difficulty + "]";
    $("trackSub").textContent = [
      bm.keys + "K",
      "OD" + bm.od,
      rp.mods || "无 Mod",
      rp.player ? "by " + rp.player : "",
      rp.date || "",
    ]
      .filter(Boolean)
      .join("  ·  ");
    document.title = bm.title + " [" + bm.difficulty + "] · 回放分析";
  }

  function renderLibrary(info) {
    const chip = $("libChip");
    const t = $("libChipText");
    if (!info || !info.count) {
      chip.classList.add("off");
      chip.classList.remove("ok");
      t.textContent = "未找到曲库";
      return;
    }
    chip.classList.add("ok");
    chip.classList.remove("off");
    t.textContent = info.count + " 张谱面";
  }

  // ---------------------------------------------------------------- 总评
  // 「如果解决了容易解决的失误」的预期成绩。数据来自 analyze 的 projection：
  // 三类成因各修 10%（至少 1 个、优先挑损失最小的），修好按 300 计，
  // 分数用官方 ScoreV1 公式算（不是比例拟合）。口径写进 title，别让人自己猜。
  function renderProjection(data) {
    const box = $("heroProjection");
    if (!box) return;
    const pj = data && data.projection;
    if (!pj || !pj.fixable) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    clearNode(box);
    box.appendChild(
      document.createTextNode("把 " + pj.fixable + " 个容易改善的失误修好 → v1 ")
    );
    const b1 = el("b", null, pj.projected.accuracy.toFixed(2) + "%");
    const b2 = el("b", null, fmtInt(pj.projected.score));
    box.appendChild(b1);
    box.appendChild(document.createTextNode(" · "));
    box.appendChild(b2);
    box.appendChild(document.createTextNode(" 分"));
    const g = el("span", "gain", "（+" + pj.gain.accuracy.toFixed(2) + "% · +" + fmtInt(pj.gain.score) + "）");
    box.appendChild(g);
    box.title =
      "现在：" + pj.current.accuracy.toFixed(2) + "% / " + fmtInt(pj.current.score) + " 分（最大连击 " + pj.current.maxCombo + "）\n" +
      "预期：" + pj.projected.accuracy.toFixed(2) + "% / " + fmtInt(pj.projected.score) + " 分（最大连击 " + pj.projected.maxCombo + "）\n" +
      "口径：三类成因各只修 10%（至少 1 个），优先挑损失最小的（200 比漏接好修）；修好按 300 计，不给满分。\n" +
      (pj.note || "");
  }

  // 段位估算：MSD 那条链走 MinaCalc，段位这张卡片改用 Sunny 星级查表。
  // 估算器在前端跑（ES 模块），失败就保留 MinaCalc 的兜底文案，不影响页面其他部分。
  // 返回值给调用方用：相似谱面要按段位找，得等这里算完（离线报告没有估算器，返回 null）。
  async function applySunnyDan(data) {
    const cell = $("msdDan");
    const note = $("msdDanNote");
    if (!cell || !note || !window.Estimator || !data || !data.session) return null;
    const rate = Number((data.replay && data.replay.rate) || 1) || 1;
    const notes = Number(data.beatmap && data.beatmap.notes) || 0;
    let res;
    try {
      res = await window.Estimator.estimate(data.session, rate, { fast: notes > 30000 });
    } catch (e) {
      return null;
    }
    if (!res || !res.ok || (window.App && window.App.state && window.App.state.data !== data)) return null;
    cell.textContent = res.label;
    const speed = rate === 1 ? "原速" : (rate > 1 ? "DT " : "HT ") + rate.toFixed(2) + "×";
    const parts = [];
    const methodName = res.method === "roxy" ? "Roxy" : (res.method === "azusa" ? "Azusa" : "Sunny");
    if (res.method === "roxy") {
      parts.push("Roxy " + Number(res.numeric).toFixed(2));
    } else if (res.method === "azusa") {
      parts.push("Azusa " + Number(res.numeric).toFixed(2));
    } else {
      parts.push("Sunny " + Number(res.rcStar).toFixed(2) + " 星" + (res.fast ? "（大图快速估算）" : ""));
    }
    if (res.lnStar > 0) parts.push("LN " + Number(res.lnStar).toFixed(2));
    note.textContent = parts.join(" · ") + " · " + speed;
    note.title =
      "段位来源：" + methodName + "。\n" +
      "本次按键占比 " + (res.lnRatio * 100).toFixed(1) + "%，倍率 " + speed + "。\n" +
      "Sunny 给的是星级，Azusa/Roxy 给的是 RC 数值难度，两者不是同一量纲；" +
      "左边的 MSD 来自 MinaCalc，只看谱面本身，不随倍率变化。";
    // 段位算完了：让报告按这个段位重算练习倍率（11 段以上给 0.95）。
    // 只改建议里的倍率和文案，失败就保持首屏那份 MSD 兜底的结果。
    if (window.Practice && window.Practice.syncAdvice) {
      window.Practice.syncAdvice(data, res.label);
    }
    return res;
  }

  // 键型构成：把块级粗分类按物件数汇总成一条堆叠条 + 图例（osu! 配色）
  const PATTERN_COLORS = { stack: "#ff66aa", cut: "#66ccff", spam: "#a78bfa", tech: "#ffcc22", ln: "#55dd88", calm: "#948aa8" };

  // 这里的 lnShare 是"长条音符占全部音符的比例"，和玩家数出来的 RC/LN 对得上。
  // （键型块的比例会低不少：长条在块里稀疏，一张 40% 长条的图按块只数得出 29%。）
  function mapClassText(info) {
    if (!info || !info.label) return "";
    var group = info.group || info.key;
    if (group === "hybrid" || group === "ln") {
      return "整图类型：" + info.label
        + "（长条音符占 " + info.lnShare + "%，常规音符占 " + (100 - info.lnShare).toFixed(1) + "%）"
        + " · 长条的准确率口径不同，这张图不计入个人段位估算";
    }
    return "整图类型：" + info.label;
  }

  function renderPatternShare(data) {
    const bar = $("patternBar");
    const legend = $("patternLegend");
    if (!bar || !legend) return;
    clearNode(bar);
    clearNode(legend);
    const card = $("patternCard");
    const items = (data && data.patternShare) || [];
    if (!items.length) {
      if (card) card.hidden = true;
      return;
    }
    if (card) card.hidden = false;
    // 整图大类：LN 占压倒性就是 LN 图，RC 与 LN 都不占压倒性就是 Hybrid
    const mc = $("mapClass");
    if (mc) {
      const text = mapClassText((data && data.mapClass) || null);
      mc.textContent = text;
      mc.hidden = !text;
    }
    const total = items.reduce((s, x) => s + Number(x.share || 0), 0) || 1;
    const detail = new Map(((data && data.patternDetail) || []).map((x) => [x.key, x]));
    items.forEach((it) => {
      const color = PATTERN_COLORS[it.key] || "var(--accent)";
      const seg = document.createElement("span");
      seg.style.width = (Number(it.share || 0) / total) * 100 + "%";
      seg.style.background = color;
      seg.title = it.label + " " + it.share + "%";
      bar.appendChild(seg);

      const li = document.createElement("li");
      const dot = document.createElement("i");
      dot.style.background = color;
      const name = document.createElement("b");
      name.textContent = it.label;
      li.appendChild(dot);
      li.appendChild(name);
      li.appendChild(document.createTextNode(" " + it.share + "%"));

      // 大类下面再列细分键型。细分是段落级的，一类通常只有 2~3 个名字，
      // 列三个既不会挤，也不会漏掉占比很小的那一项（比如 calm 段里的 LN）。
      // 长条段以前细分永远是"LN 100%"（和类名重复）所以不列，现在会分成
      // Release / Density / Coordination / Mixed，必须列出来。
      const d = detail.get(it.key);
      if (d && d.items && d.items.length) {
        const sub = document.createElement("em");
        sub.className = "pattern-sub";
        sub.textContent = d.items
          .slice(0, 3)
          .map((x) => x.label + " " + x.share + "%")
          .join(" · ");
        li.appendChild(sub);
      }
      legend.appendChild(li);
    });
  }

  // 谱面难度页：MSD 数字 + 段位换算 + 段位标尺
  // 段位不在这里算：它要等异步的 Sunny 估算（相似谱面还得靠它），
  // 由调用方先画 MSD、再调 applySunnyDan 覆写段位格。
  function renderMsd(data) {
    const box = $("msdOverall");
    if (!box) return;
    const m = (data && data.msd) || {};
    if (!m.available) {
      box.textContent = "—";
      $("msdDan").textContent = "—";
      $("msdDanNote").textContent = m.error || "MinaCalc 不可用";
      $("msdMeta").textContent = "";
      renderAnchor(null);
      return;
    }
    box.textContent = m.overall.toFixed(2);
    const dn = m.dan || {};
    $("msdDan").textContent = dn.label || "—";
    $("msdDanNote").textContent = dn.tier === "extra"
      ? "超出 10 段（REFORM EXTRA 层）"
      : dn.next ? "距「" + dn.next + "」还差 " + dn.gap.toFixed(2) + " MSD" : "参照 REFORM 段位标尺";
    const meta = $("msdMeta");
    clearNode(meta);
    // 只写「行数 / 达成目标」：不写"原速"，因为回放可能自带 DT/HT，
    // 写"原速"会让人以为这个数已经按倍率换算过。
    meta.appendChild(document.createTextNode("谱面行数 " + m.rows + " 行 / Etterna AA"));
    meta.title =
      "行数 " + m.rows + "：喂给 MinaCalc 的谱面行数（同一时刻的多押合并成一行）\n" +
      "Etterna AA：难度按「打到 93%（Etterna 的 AA）」这个目标算——目标定得越高，MSD 越大\n" +
      "这个数只看谱面本身，不会因为回放里开了 DT/HT 而变化";

    // 段位标尺已换成锚度参考（锚度卡片自己渲染）
    renderAnchor(data && data.anchor);
  }

  // 锚度：当前谱面的百分位、顺位与链统计。
  // 只在叠 / 切两个大类下出现；其它键型或数据缺失时整块隐藏。
  // 不放参考图——参照集里的图跟用户手上的图差得太远，列出来反而干扰判断。
  function renderAnchor(a) {
    const cur = $("anchorCurrent");
    const tip = $("anchorVibro");
    if (!cur) return;
    clearNode(cur);
    cur.hidden = true;
    if (tip) tip.hidden = true;

    const note = (text) => {
      cur.hidden = false;
      cur.appendChild(el("p", "anchor-empty muted", text));
    };
    if (!a) return note("这张图的键型不属于叠 / 切，锚度不适用");
    if (a.error) return note("锚度的参照数据缺失，暂时无法比对");

    cur.hidden = false;
    const big = el("div", "anchor-score");
    big.appendChild(el("strong", null, String(a.score)));
    big.appendChild(el("span", null, a.kind === "cut" ? "切锚度" : "叠锚度"));
    big.appendChild(el("em", "anchor-rank", "第 " + a.rank + " / " + a.total + " 张"));

    const stat = el("div", "anchor-stat");
    stat.textContent = "覆盖 " + a.coverage + "% · 平均链 " + a.avgLen + " · 最大链 " + a.longest;
    stat.title =
      "覆盖：有多少比例的音符落在同轨连打里\n" +
      "平均链：每一串同轨连打平均连着几个音符\n" +
      "最大链：最长的那一串连着几个音符";

    const hint = el("p", "anchor-note",
      "平均链 = 每串同轨连打平均几个音符；最大链 = 最长的一串有几个。数值越大，同轨重复越密。");
    cur.append(big, stat, hint);
    if (tip && a.vibro) tip.hidden = false;
  }

  function modelScore(data) {
    const sm = data.summary || {};
    if (data.judgeMode === "v2" || data.judgeMode === "classic") {
      return data.judgeModel === "lazer" ? sm.scoreV2Lazer : sm.scoreV2;
    }
    return data.projection && data.projection.current && data.projection.current.score;
  }

  // ---------------------------------------------------------------- 简易模式
  // Intro 1 ~ Reform 3 收起的是"逐点分析"那一类页签（时间轴、失误清单、细节数据），
  // 总览里的图表和「谱面难度」照旧——新手同样要看这些。
  // 判定在后端（report.SIMPLE_DAN），这里只负责收放界面。
  const SIMPLE_TABS = ["timeline", "errors", "details"];

  function applySimpleMode(on) {
    document.body.classList.toggle("is-simple", !!on);
    // 跟打开放到 Reform 4 及以下，段位跨线时按钮要跟着开/关
    if (window.App && typeof window.App.updatePlayalongGate === "function") {
      window.App.updatePlayalongGate();
    }
    if (!on) return;
    // 正停在被收起的页签上时回到总览，别留一个空白页
    const active = document.querySelector(".rail-btn.is-active");
    if (active && SIMPLE_TABS.indexOf(active.dataset.tab) >= 0) {
      const overview = document.querySelector('.rail-btn[data-tab="overview"]');
      if (overview) overview.click();
    }
  }

  function renderHero(data) {
    const ev = data.evaluation || {};
    applySimpleMode(!!ev.simple);
    const sm = data.summary || {};
    const card = $("heroCard");
    card.className = "card glass hero grade-" + (ev.grade || "B").replace("+", "");

    $("gradeLetter").textContent = ev.grade || "–";
    $("heroDesc").textContent = ev.gradeDesc
      ? ev.gradeDesc + " · 准确率(" + (data.judgeMode === "classic" ? "classic" : data.judgeMode === "v2" ? "v2" : "v1") + ") "
        + fmtPct(sm.accuracy) + " · UR " + Number(sm.ur || 0).toFixed(0)
      : "";

    // 圆环按官方 osu! 评级给角度：SS / S 满圈，往下逐级递减，与回放原分评级口径统一。
    const RING_RATIO = { SSH: 1, SH: 1, SS: 1, S: 1, A: 0.84, B: 0.68, C: 0.52, D: 0.36, F: 0.12 };
    const circumference = 2 * Math.PI * 50;
    const graded = RING_RATIO[ev.grade];
    const ratio = graded !== undefined ? graded : Math.max(0.02, Math.min(1, (sm.accuracy || 0) / 100));
    const ring = $("ringFg");
    ring.style.strokeDasharray = String(circumference);
    ring.style.strokeDashoffset = String(circumference);
    requestAnimationFrame(() => {
      ring.style.strokeDashoffset = String(circumference * (1 - ratio));
    });

    renderProjection(data);

    const badges = $("heroBadges");
    clearNode(badges);

    const original = sm.native && Number.isFinite(sm.originalScore);
    const score = original ? sm.originalScore : modelScore(data);
    if (Number.isFinite(score)) {
      const wrap = el("div", "badge " + (data.judgeMode === "v1" ? "badge-v1" : "badge-v2"));
      const label = original ? "回放原分" : (data.judgeMode === "v1" ? "V1 换算" : "V2 换算");
      wrap.appendChild(el("span", null, label));
      wrap.appendChild(el("strong", null, fmtInt(score)));
      if (sm.rank) wrap.appendChild(el("em", "badge-grade", sm.rank));
      wrap.title = (original ? "分数取自回放。 " : "按当前口径重算。 ") +
        (sm.rankSource === "replay" ? "评级取自回放。" : "评级按判定分布估算。");
      badges.appendChild(wrap);
    }

    (ev.badges || []).forEach((b) => {
      const wrap = el("div", "badge");
      const recorded = b.key === "combo" && original && Number.isFinite(sm.originalCombo);
      wrap.appendChild(el("span", null, recorded ? "最大连击（回放）" : b.label));
      wrap.appendChild(el("strong", null, recorded ? String(sm.originalCombo) : b.value));
      badges.appendChild(wrap);
    });

    // 段位变动跟着这次导入走：切 V1 / V2 会重画整块徽章，所以放在最后按数据补回来
    renderDanChange(data);

    renderHeroText(data);

    renderAdviceList(data);
    renderProgress(data);
  }

  // 标题、段落、亮点、短板这一整块文字。段位估算跑完可能把简版换成完整版
  // （或者反过来），那时只换这几段，不动徽章和圆环——重画徽章会把段位变动一起抹掉。
  function renderHeroText(data) {
    const ev = (data && data.evaluation) || {};
    $("heroHeadline").textContent = ev.headline || "";
    const paras = $("heroParas");
    clearNode(paras);
    (ev.paragraphs || []).forEach((p) => paras.appendChild(el("p", null, p)));
    renderHeroLists(data);
  }

  function renderHeroLists(data) {
    const ev = (data && data.evaluation) || {};
    const st = $("listStrengths");
    const wk = $("listWeaknesses");
    if (!st || !wk) return;
    clearNode(st);
    clearNode(wk);
    (ev.strengths && ev.strengths.length ? ev.strengths : ["—"]).forEach((s) => st.appendChild(el("li", null, s)));
    (ev.weaknesses && ev.weaknesses.length ? ev.weaknesses : ["—"]).forEach((s) => wk.appendChild(el("li", null, s)));
  }

  // 本次导入让「成长页的综合段位」动了多少。数据由服务端回填段位时一起算好
  // （折合公式在 Python 那边，页面不重复实现），这里只负责画。
  // 涨绿跌红：这是玩家的水平读数，和股票相反。
  function renderDanChange(data) {
    const host = $("heroBadges");
    if (!host) return;
    const old = $("danChangeBadge");
    if (old) old.remove();
    const change = data && data.danChange;
    if (!change) return;
    const delta = Number(change.delta);
    if (!Number.isFinite(delta) || !delta) return;
    const up = delta > 0;
    const wrap = el("div", "badge badge-dan " + (up ? "is-up" : "is-down"));
    wrap.id = "danChangeBadge";
    wrap.appendChild(el("span", null, "综合段位"));
    wrap.appendChild(el("strong", null,
      Number(change.from).toFixed(2) + " → " + Number(change.to).toFixed(2)));
    wrap.appendChild(el("em", "badge-delta", (up ? "▲ +" : "▼ ") + Math.abs(delta).toFixed(2)));
    wrap.title =
      "成长页的综合段位（最好的 50 局加权）：" + (change.fromLabel || change.from) +
      " → " + (change.toLabel || change.to) + "\n" +
      "这一局把估算值" + (up ? "拉高" : "拉低") + "了 " + Math.abs(delta).toFixed(2) + " 段" +
      (change.count ? "（参与评估 " + change.count + " 局）" : "") + "。";
    host.appendChild(wrap);
  }

  // 记在当前这份分析结果上，切 V1 / V2 重画 hero 时还能补回来
  function applyDanChange(data, change) {
    if (data) data.danChange = change || null;
    renderDanChange(data);
  }

  // 建议列表单独一个函数：段位估算完成后要按新倍率重画这一块，不动整张 hero。
  function renderAdviceList(data) {
    const ev = (data && data.evaluation) || {};
    const advice = $("adviceList");
    clearNode(advice);
    (ev.advice || []).forEach((a, i) => {
      const li = el("li");
      if (i === 0) li.classList.add("is-first");
      const h = el("h4", null, a.title || "");
      if (i === 0) h.appendChild(el("span", "adv-rank", "先做这个"));
      if (a.tag && CATS[a.tag]) {
        const tag = el("span", "adv-tag", "针对「" + CATS[a.tag].short + "」");
        h.appendChild(tag);
      }
      li.appendChild(h);
      li.appendChild(el("p", null, a.body || ""));

      // 同类里被合并掉的那几条：降级成子项，别和主建议抢位置
      if (a.subs && a.subs.length) {
        const ul = el("ul", "adv-subs");
        a.subs.forEach((t) => ul.appendChild(el("li", null, t)));
        li.appendChild(ul);
      }

      // 带具体时间的建议可以直接跳过去看，不用自己拖进度条
      if (a.timeRange && a.timeRange.length === 2) {
        const btn = el("button", "adv-jump",
          "跳到 " + fmtTime(a.timeRange[0]) + " 看这一段");
        btn.type = "button";
        btn.addEventListener("click", () => {
          if (window.UI.seekTo) window.UI.seekTo(a.timeRange[0]);
        });
        li.appendChild(btn);
      }

      // 同一段还能直接做成练习谱面：裁到整八拍、速度与音频一起改、前面补 3 秒空白。
      // 倍率跟着建议走：Reform 10 及以下只有 0.9，Alpha 以上是两档（0.95/0.9 或 0.96/0.92），
      // 每档一个按钮，按哪个就是哪张谱面。降速版叫 Slice、提速版叫 Rate（难度名前缀）。
      const rates = a.rates || (a.rate ? [a.rate] : []);
      // 全曲提速建议没有 timeRange，靠 fullMap 标记
      if ((a.timeRange || a.fullMap) && rates.length && data.session && window.Practice) {
        rates.forEach((r) => {
          const rate = Number(r) || 0.9;
          const up = rate > 1;
          const label = window.Practice.rateLabel ? window.Practice.rateLabel(rate) : "Slice" + rate;
          const cut = el("button", "adv-cut",
            "生成 " + label + "（" + rate.toFixed(2) + "×）");
          cut.type = "button";
          cut.title = up
            ? "整曲提到 " + rate.toFixed(2) + "×（不裁段），生成可直接并进原图包的 .osz"
            : "裁到整八拍、连音频一起降到 " + rate.toFixed(2) + "×，生成可直接并进原图包的 .osz";
          cut.addEventListener("click", () => window.Practice.generate(data, a, cut, rate));
          li.appendChild(cut);
        });
      }

      // 需要改倍速的建议：每一档都算一次段位，让用户自己挑要哪个速度
      rates.forEach((r) => {
        const line = rateLine(r, data);
        if (line) li.appendChild(line);
      });
      advice.appendChild(li);
    });
  }

  // 建议里要求降速时，顺手把「按这个倍率是什么段位」算出来。
  // 估算器在前端跑（ES 模块），失败或没有会话（离线报告）就整行不显示。
  function rateLine(rate, data) {
    const session = data && data.session;
    const now = Number((data.replay && data.replay.rate) || 1) || 1;
    // 这里都是**绝对**倍率（谱面上标多少就是多少）：练习谱面烘进去的是 0.9 / 0.95
    // 这种速度，不是「在当前倍率上再乘一下」。DT 局会和当前 1.5× 并排显示。
    const want = Number(rate);
    if (!session || !Number.isFinite(want) || !window.Estimator || !window.Estimator.estimate) {
      return null;
    }
    const target = want;
    const notes = Number((data.beatmap && data.beatmap.notes) || 0);
    const fast = notes > 30000;
    const line = el("p", "adv-rate", "正在估算 " + target.toFixed(2) + "× 的段位…");
    Promise.all([
      window.Estimator.estimate(session, target, { fast }),
      Math.abs(target - now) < 1e-9 ? Promise.resolve(null) : window.Estimator.estimate(session, now, { fast }),
    ]).then(([slow, cur]) => {
      if (!slow || !slow.ok) { line.remove(); return; }
      let text;
      // 提速建议显示「提到」，降速建议显示「降到」，别让同一句话在两种场景下自相矛盾
      const verb = target > now + 1e-9 ? "提到" : "降到";
      if (cur && cur.ok && cur.label === slow.label) {
        // 段位没变说明这一档改写对难度评价没影响，练它不如换张图——这本身是信息
        text = target.toFixed(2) + "× 与当前都是 " + slow.label +
          (target > now + 1e-9 ? "，提速不会让它明显变难" : "，降速不会让它明显变简单");
      } else {
        text = verb + " " + target.toFixed(2) + "× 大约是 " + slow.label;
        if (cur && cur.ok) text += "（当前 " + now.toFixed(2) + "× 是 " + cur.label + "）";
      }
      line.textContent = text;
    }).catch(() => line.remove());
    return line;
  }

  // 同一张图打过多次时画走势：准确率与 UR 两条线，点少也能看清方向。
  // 只比同一倍率的记录（后端已经按 rate 过滤），否则两个数不在同一把尺子上。
  function renderProgress(data) {
    const card = $("progressCard");
    if (!card) return;
    const hist = (data && data.history) || null;
    const past = (hist && hist.items) || [];
    // 走势一律按 V1 口径：历史行存的就是 V1，这里要是跟着顶部口径换成 V2，
    // 同一份回放会因为当前页签不同画出两个不同的点（同一局出现两个成绩）。
    const cur = (((data || {}).modes || {}).v1 || {}).summary || (data && data.summary) || {};
    // 至少要有一次历史 + 本次，两点才连得成线
    if (!past.length || !Number.isFinite(Number(cur.accuracy))) {
      card.hidden = true;
      return;
    }
    card.hidden = false;
    const rate = Number((hist && hist.rate) || 1) || 1;
    const last = past[past.length - 1];
    const dAcc = Number(cur.accuracy) - Number(last.acc || 0);
    const dUr = Number(cur.ur) - Number(last.ur || 0);
    $("progressMeta").textContent =
      "第 " + ((hist.previousCount ?? past.length) + 1) + " 次 · " + (rate === 1 ? "原速" : rate.toFixed(2) + "×") + " · V1";

    const accTxt = fmtPct(cur.accuracy);
    const urTxt = Number(cur.ur || 0).toFixed(0);
    const dAccTxt = (dAcc >= 0 ? "+" : "") + dAcc.toFixed(2);
    const dUrTxt = (dUr >= 0 ? "+" : "") + dUr.toFixed(0);
    $("progressLine").textContent =
      "上次 " + last.acc.toFixed(2) + "% / UR " + last.ur.toFixed(0) +
      "，这次 " + accTxt + " / UR " + urTxt +
      "（准确率 " + dAccTxt + " 个百分点，UR " + dUrTxt + "）。UR 越低越好。";

    progressPoints = past.map((it) => ({ acc: Number(it.acc) || 0, ur: Number(it.ur) || 0 }))
      .concat([{ acc: Number(cur.accuracy) || 0, ur: Number(cur.ur) || 0 }]);
    drawProgressChart();
  }

  // 只在卡片真的可见时画（切到总览页、窗口尺寸变化都会重新调）
  function drawProgressChart() {
    const canvas = $("chartProgress");
    if (!canvas || !progressPoints || !progressPoints.length) return;
    if (!canvas.clientWidth) return;
    if (window.Charts && window.Charts.drawTrend) {
      // 高度必须显式给：canvas 的 CSS 是 height:auto，交给它自己量 clientHeight
      // 会读到上一次的物理高度，越画越高。
      window.Charts.drawTrend(canvas, progressPoints, { height: 180 });
    }
  }

  // ---------------------------------------------------------------- 失误成因（甜甜圈）
  function drawDonut(canvas, counts, total) {
    const dpr = window.devicePixelRatio || 1;
    const css = 152;          // 与 .donut-wrap 保持一致
    canvas.width = css * dpr;
    canvas.height = css * dpr;
    canvas.style.width = css + "px";
    canvas.style.height = css + "px";
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, css, css);

    const cx = css / 2;
    const cy = css / 2;
    const r = 57;
    const lineWidth = 17;
    let start = -Math.PI / 2;
    const sum = Math.max(1, total);

    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = readTheme().donutTrack || "rgba(255,255,255,0.08)";
    ctx.lineWidth = lineWidth;
    ctx.stroke();

    Object.keys(CATS).forEach((k) => {
      const v = counts[k] || 0;
      if (!v) return;
      const angle = (v / sum) * Math.PI * 2;
      // 相邻段之间留一点缝，但缝隙不能超过这一段的四分之一：
      // distraction 只有 2/482 时角度约 0.026，固定减 0.02 会让终点跑到起点前面，
      // canvas 会按顺时针补一整圈 —— 表现就是"一小段紫色盖住整张图"。
      const pad = Math.min(0.02, angle * 0.2);
      ctx.beginPath();
      ctx.arc(cx, cy, r, start + pad, start + angle - pad);
      ctx.strokeStyle = catHex(k);
      ctx.lineWidth = lineWidth;
      ctx.lineCap = "butt";
      ctx.stroke();
      start += angle;
    });
  }

  function renderCategories(data) {
    const cat = data.categories || {};
    const counts = cat.counts || {};
    const total = cat.total || 0;
    $("catTotal").textContent = total;
    drawDonut($("donutCat"), counts, total);

    const legend = $("catLegend");
    clearNode(legend);
    Object.keys(CATS).forEach((k) => {
      const v = counts[k] || 0;
      const pct = total ? Math.round((v / total) * 100) : 0;
      const li = el("li");
      const sw = el("i", "sw");
      // DOM 元素直接用 var()，主题切换时自动跟着变；canvas 才需要 catHex()
      sw.style.background = CATS[k].color;
      li.appendChild(sw);
      li.appendChild(el("span", "lg-name", CATS[k].label));
      li.appendChild(el("span", "lg-val", v + " · " + pct + "%"));
      const conf = (cat.avgConfidence || {})[k];
      if (conf) li.appendChild(el("span", "lg-conf", "可信 " + Math.round(conf * 100) + "%"));
      legend.appendChild(li);
    });

    const strip = $("catStats");
    clearNode(strip);
    const prof = cat.profile || {};
    // UR 在顶栏徽章里已经有了，这里只放两项补充指标：整局偏移与本图掉准分界
    const hasCeiling = Number(prof.ceiling) > 0;
    const items = [
      { b: fmtSigned(prof.global_bias, 1) + "ms", s: "整局偏移", tip: "带符号中位偏差：负 = 整体打早，正 = 整体打晚。" },
      {
        b: hasCeiling ? Number(prof.ceiling).toFixed(1) + " NPS" : "未触及",
        s: "本图掉准分界",
        tip: "仅代表本张谱面内失误率开始明显上升的密度分界，并非绝对手速上限；显示「未触及」表示本局全程未撞到密度瓶颈。",
      },
    ];
    items.forEach((it) => {
      const box = el("div", "st");
      if (it.tip) box.title = it.tip;
      box.appendChild(el("b", null, it.b));
      box.appendChild(el("span", null, it.s));
      strip.appendChild(box);
    });
  }

  // ---------------------------------------------------------------- 元信息
  function renderMeta(data) {
    const bm = data.beatmap || {};
    const rp = data.replay || {};
    const sm = data.summary || {};
    const kv = $("metaKv");
    clearNode(kv);
    const rows = [
      ["谱面", bm.artist + " - " + bm.title],
      ["难度", bm.difficulty + "（" + bm.keys + "K）"],
      ["OD / HP", Number(bm.od).toFixed(1) + " / " + Number(bm.hp || 0).toFixed(1)],
      ["BPM", bm.bpmRange && bm.bpmRange[0] !== bm.bpmRange[1] ? bm.bpmRange[0] + "–" + bm.bpmRange[1] : String(bm.bpm)],
      ["时长", fmtTime(bm.duration)],
      ["物件 / 长条", bm.notes + " / " + bm.holds],
      ["NPS 均 / 峰", bm.nps + " / " + bm.peakNps],
      ["Mod", rp.mods || "无"],
    ];
    if (sm.native && Number.isFinite(sm.originalScore)) {
      rows.push(["回放原分", fmtInt(sm.originalScore)], ["回放最大连击", fmtInt(sm.originalCombo)]);
      if (Number.isFinite(rp.scoreWithoutMods) && rp.scoreWithoutMods !== sm.originalScore) {
        rows.push(["回放分（无模组加成）", fmtInt(rp.scoreWithoutMods)]);
      }
      const check = rp.verified;
      if (check) {
        const diff = Object.values(check.differences || {}).reduce((sum, n) => sum + Math.abs(n), 0) / 2;
        rows.push(["判定核对 · " + String(check.mode || "").toUpperCase(), !check.comparable
          ? "总数不符，无法比较" : check.exact ? "六档一致" : "六档计数差 " + diff]);
      }
    }
    const mode = String(data.judgeMode || "v1").toUpperCase();
    rows.push(["准确率 · " + mode, fmtPct(sm.accuracy)]);
    if (data.judgeMode === "v2" || data.judgeMode === "classic") {
      rows.push(["stable V2 重算", fmtInt(sm.scoreV2)], ["lazer 重算（无模组加成）", fmtInt(sm.scoreV2Lazer)]);
    } else if (Number.isFinite(modelScore(data))) {
      rows.push(["V1 重算", fmtInt(modelScore(data))]);
    }
    rows.push(
      [sm.rankSource === "replay" ? "回放评级" : "换算评级", sm.rank || "—"],
      ["重算最大连击", String(sm.maxCombo)],
      ["空按", String(sm.ghosts || 0)],
      ["分析耗时", (data.elapsedMs || 0) + " ms"]
    );
    // Random 会打乱列序：把推断结果留在面板里，别只在弹一下的提示里出现过
    if (rp.columnOrder && rp.columnOrder.length) {
      const at = rows.findIndex(([k]) => k === "Mod");
      rows.splice(at + 1, 0, ["列序（Random）",
        rp.columnOrder.map((pressCol, noteCol) => noteCol + "→" + pressCol).join("、")]);
    }
    rows.forEach(([k, v]) => {
      const d = el("div");
      // 谱面那一行的值是一条完整的「艺人 - 曲名」，独占一行才不会挤成三行
      if (k === "谱面") d.className = "kv-wide";
      d.appendChild(el("dt", null, k));
      d.appendChild(el("dd", null, v));
      kv.appendChild(d);
    });
  }

  // ---------------------------------------------------------------- 相似谱面
  // 数据来自后端 recommend：段位与键型构成都接近的几张图，带 sayobot 的下载地址。
  // 段位是前端算出来的，所以这里是「拿到 items 再画」，不自己发请求。
  function renderSimilar(items) {
    const card = $("similarCard");
    const grid = $("similarList");
    if (!card || !grid) return;
    const list = Array.isArray(items) ? items : [];
    clearNode(grid);
    if (!list.length) {
      card.hidden = true;
      return;
    }

    list.forEach((it) => {
      const node = document.createElement("article");
      node.className = "map-card";

      // 下载绑在封面上：和「随机找图」一致，只有封面是链接，其余不抢点击
      const cover = document.createElement("a");
      cover.className = "map-cover";
      cover.href = it.downloadUrl || "#";
      cover.target = "_blank";
      cover.rel = "noopener noreferrer";
      cover.title = "点击封面下载 " + (it.title || "") + "（.osz）";
      // 和随机找图同一套下载器：分段并发，失败退回直链
      if (window.MapDownload) window.MapDownload.attach(cover, it.downloadUrl, it);

      const img = document.createElement("img");
      // 封面按图集 id 拼，和随机找图同一个 CDN；断网时退成渐变底色
      img.src = "https://assets.ppy.sh/beatmaps/" + it.sid + "/covers/cover.jpg";
      img.alt = "";
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", () => { img.remove(); cover.classList.add("is-blank"); });
      cover.appendChild(img);

      const tip = document.createElement("span");
      tip.className = "map-cover-tip";
      tip.textContent = "点击下载 .osz";
      cover.appendChild(tip);

      // 段位放左上角：它比 BPM 更能说明"这张和你现在打的差多少"
      const danBadge = document.createElement("span");
      danBadge.className = "map-dan is-text";
      danBadge.textContent = it.dan || "";
      const gap = Number(it.danGap);
      danBadge.title = gap > 0 ? "比你这一局高 " + gap + " 档" : gap < 0 ? "比你这一局低 " + -gap + " 档" : "和你这一局同一档";
      cover.appendChild(danBadge);

      const info = document.createElement("div");
      info.className = "map-info";

      const title = document.createElement("div");
      title.className = "map-title";
      title.textContent = it.artist ? it.artist + " - " + it.title : (it.title || "（无标题）");

      const ver = document.createElement("div");
      ver.className = "map-version";
      ver.textContent = it.version || "";

      const foot = document.createElement("div");
      foot.className = "map-foot";
      // 键型中文名由后端给（和「键型构成」卡片同一张表），前端不再维护第二份
      const cat = it.label || it.dominant || "";
      const share = Number(it.dominantShare);
      const bits = [
        cat ? cat + (share > 0 ? " " + Math.round(share * 100) + "%" : "") : "",
        it.bpm ? "BPM " + Math.round(it.bpm) : "",
        it.similarity ? "相似度 " + Math.round(it.similarity * 100) + "%" : "",
      ].filter(Boolean);
      bits.forEach((text) => {
        const chip = document.createElement("span");
        chip.className = "map-chip";
        chip.textContent = text;
        foot.appendChild(chip);
      });

      // 悬浮说明里补上不占正文的细节（MSD、BPM 差、是否放宽）
      node.title = [
        it.msd ? "MSD " + Number(it.msd).toFixed(1) : "",
        it.bpmGap !== null && it.bpmGap !== undefined ? "BPM 相差 " + (it.bpmGap > 0 ? "+" : "") + it.bpmGap + "%" : "",
        it.shareLabel ? "键型构成 " + it.shareLabel : "",
        it.relaxed ? "候选不够，已放宽段位门槛" : "",
      ].filter(Boolean).join("\n");

      info.append(title, ver, foot);
      node.append(cover, info);
      grid.appendChild(node);
    });
    card.hidden = false;
  }

  // ---------------------------------------------------------------- 分段条
  function renderSections(data) {
    const body = $("sectionsBody");
    clearNode(body);
    const names = ["前段", "中段", "后段"];
    (data.sections || []).forEach((s) => {
      const row = el("div", "bar-row is-sections");
      row.appendChild(el("span", null, names[s.index] || "第" + (s.index + 1) + "段"));
      const track = el("div", "bar-track");
      const fill = el("div", "bar-fill" + (s.acc < 90 ? " warn" : ""));
      fill.style.width = Math.max(2, s.acc) + "%";
      track.appendChild(fill);
      row.appendChild(track);
      // 一行放不下（窄屏会折成「97.0% · UR」+「209」两截），改成两行：上面准确率、
      // 下面 UR 与漏接数，数字都用等宽字体对齐
      const val = el("span", "bar-val is-stack");
      val.appendChild(el("b", null, fmtPct(s.acc, 1)));
      val.appendChild(el("i", null,
        "UR " + (s.ur === null ? "—" : Number(s.ur).toFixed(0)) +
        " · MISS " + (s.miss === undefined ? "—" : s.miss)));
      row.appendChild(val);
      body.appendChild(row);
    });
    if (!(data.sections || []).length) body.appendChild(el("p", "muted", "暂无分段数据"));
  }

  // ---------------------------------------------------------------- 判定分布
  function renderJudgeBars(data) {
    const body = $("judgeBars");
    clearNode(body);
    const counts = (data.summary || {}).counts || {};
    const order = [
      ["perfect", "MAX", "--j-max"],
      ["great", "300", "--j-300"],
      ["good", "200", "--j-200"],
      ["ok", "100", "--j-100"],
      ["meh", "50", "--j-50"],
      ["miss", "MISS", "--j-miss"],
    ];
    const max = Math.max.apply(
      null,
      order.map((o) => counts[o[0]] || 0).concat([1])
    );
    order.forEach(([key, label, colorVar]) => {
      const v = counts[key] || 0;
      const row = el("div", "bar-row");
      row.appendChild(el("span", null, label));
      const track = el("div", "bar-track");
      const fill = el("div", "bar-fill is-judge");
      fill.style.width = Math.max(1, (v / max) * 100) + "%";
      // 颜色交给 CSS：判定色由变量传入，样式只负责怎么涂
      fill.style.setProperty("--bar-color", "var(" + colorVar + ")");
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(el("span", "bar-val", String(v)));
      body.appendChild(row);
    });
  }

  // ---------------------------------------------------------------- 原始统计表
  function renderRawTable(data) {
    const table = $("rawTable");
    clearNode(table);
    const head = el("thead");
    const hr = el("tr");
    ["列", "物件", "失误", "失误率", "平均偏差", "|偏差|中位", "标准差"].forEach((h) => hr.appendChild(el("th", null, h)));
    head.appendChild(hr);
    table.appendChild(head);
    const body = el("tbody");
    (data.columnStats || []).forEach((c) => {
      const tr = el("tr");
      tr.appendChild(el("td", null, String(c.column + 1)));
      tr.appendChild(el("td", null, String(c.notes)));
      tr.appendChild(el("td", null, String(c.errors)));
      tr.appendChild(el("td", null, fmtPct((c.errorRate || 0) * 100, 1)));
      tr.appendChild(el("td", null, c.meanDelta === null ? "—" : fmtSigned(c.meanDelta, 1) + "ms"));
      tr.appendChild(el("td", null, c.absMedian === null ? "—" : Number(c.absMedian).toFixed(1) + "ms"));
      tr.appendChild(el("td", null, c.stdev === null ? "—" : Number(c.stdev).toFixed(1)));
      body.appendChild(tr);
    });
    table.appendChild(body);
  }

  // 判定码 → 样式类（0/1 共用金色，4=50 用紫色，5=MISS 用红色）
  function judgementClass(err) {
    const map = { perfect: 0, great: 1, good: 2, ok: 3, meh: 4, miss: 5 };
    const cls = map[err.judgement];
    return cls === undefined ? 5 : cls;
  }

  // ---------------------------------------------------------------- 失误清单
  // 一条失误的"副文本"（偏差 / 键型 / 密度 / 列 / 可信度）。
  // 抽出来是因为「此刻」卡片选中失误时要显示**和清单一样**的原文，两边各写一份迟早会分叉。
  function errorBits(err) {
    const bits = [];
    if (err.part === "tail") bits.push("长条尾判");
    if (err.part === "head") bits.push("长条头判");
    if (err.part === "break") bits.push("长条中断");
    if (err.delta !== null && err.delta !== undefined) bits.push("偏差 " + fmtSigned(err.delta, 0) + "ms");
    if (err.pattern) bits.push(err.pattern);
    if (err.density) bits.push(Number(err.density).toFixed(1) + " NPS");
    bits.push("第 " + (err.column + 1) + " 列");
    if (err.confidence) bits.push("判定可信度 " + Math.round(err.confidence * 100) + "%");
    // 落在这段"同类键型耐力下滑"窗口里的失误，带一个短标记；整句说明放不下，悬停看全文
    if (err.stamina) bits.push("耐力 " + err.stamina);
    return bits.join(" · ");
  }

  function errorItem(err, onSeek) {
    const li = el("div", "error-item");
    li.dataset.t = String(err.t);
    // 同一时刻可能有多个物件（多押），列号必须一起记，否则点哪个都对不上
    li.dataset.c = String(err.column);
    li.dataset.key = Math.round(err.t) + ":" + err.column;
    li.appendChild(el("span", "e-time", fmtTimeMs(err.t)));

    li.appendChild(el("span", "e-judge j-" + judgementClass(err), err.judgementLabel || err.judgement));

    const main = el("div", "e-main");
    const reason = (err.reasons && err.reasons[0]) || "没有足够证据判断原因";
    main.appendChild(el("div", "e-reason", reason));
    main.appendChild(el("div", "e-sub", errorBits(err)));
    li.appendChild(main);

    if (err.stamina) li.title = "后段耐力下滑：" + err.stamina;

    const cat = err.category || "distraction";
    const chip = el("span", "e-cat cat-" + cat);
    chip.appendChild(el("i"));
    chip.appendChild(document.createTextNode((CATS[cat] || {}).label || cat));
    if (err.secondaryLabel) chip.title = "也可能与「" + err.secondaryLabel + "」有关";
    li.appendChild(chip);

    li.addEventListener("click", () => onSeek(err.t, err));
    return li;
  }

  // 从回放里点中某个失误物件时，把失误清单里对应的那一条闪一下（不在当前页也能定位）
  function flashError(t, column) {
    const ul = $("errorList");
    if (!ul) return;
    const key = Math.round(t) + ":" + column;
    const item = ul.querySelector('[data-key="' + key + '"]');
    if (!item) return;
    ul.querySelectorAll(".is-flash").forEach((n) => n.classList.remove("is-flash"));
    item.classList.add("is-flash");
    if (typeof item.scrollIntoView === "function") {
      item.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    setTimeout(() => item.classList.remove("is-flash"), 1600);
  }

  // 时间分段标题：1000+ 条失误时靠它定位，点一下直接跳到那一段开头
  function errorGroup(bucket, count, onSeek) {
    const li = el("div", "error-group");
    const t0 = bucket * 30000;
    li.appendChild(el("span", "eg-time", fmtTime(t0) + " – " + fmtTime(t0 + 30000)));
    if (count) li.appendChild(el("em", "eg-count", count + " 条"));
    if (onSeek) li.addEventListener("click", () => onSeek(t0, null));
    return li;
  }

  function renderErrors(list, opts) {
    const ul = $("errorList");
    clearNode(ul);
    const empty = $("errorEmpty");
    empty.hidden = list.length > 0;
    const counts = (opts && opts.bucketCounts) || null;
    let last = null;
    list.forEach((e) => {
      const b = Math.floor(e.t / 30000);
      if (b !== last) {
        last = b;
        ul.appendChild(errorGroup(b, counts ? counts[b] : 0, opts && opts.onSeek));
      }
      ul.appendChild(errorItem(e, opts.onSeek));
    });
  }

  // ---------------------------------------------------------------- Toast / Loading
  let toastTimer = null;
  let toastHideTimer = null;
  function toast(msg, bad) {
    const t = $("toast");
    clearTimeout(toastTimer);
    clearTimeout(toastHideTimer);
    t.textContent = msg;
    t.classList.toggle("bad", !!bad);
    t.hidden = false;
    requestAnimationFrame(() => t.classList.add("show"));
    toastTimer = setTimeout(() => {
      t.classList.remove("show");
      toastHideTimer = setTimeout(() => (t.hidden = true), 260);
    }, bad ? 4200 : 2400);
  }

  // ---------------------------------------------------------------- 关于
  // 版本号只有一个来源：在线页是 /api/health，离线报告是 REPORT_DATA.version。
  // 拿不到就保持 "—"，不猜。
  // 更新说明：一个版本一行，点开才展开条目。只展开最新那版——
  // 二十多个版本全摊开的话，这页要滚很久才看得到下面「参考内容」。
  function renderReleases(versions) {
    const list = $("releaseList");
    if (!list) return 0;
    list.textContent = "";
    (versions || []).forEach((v, i) => {
      const row = el("details", "rel");
      if (i === 0) row.open = true;

      const sum = el("summary");
      sum.appendChild(el("b", null, "v" + v.version));
      if (i === 0) sum.appendChild(el("span", "rel-tag", "最新"));
      if (v.note) sum.appendChild(el("em", "rel-note", String(v.note).replace(/^[（(]\s*|[）)]\s*$/g, "")));
      // 1.0.0 这种只有一段话的版本，条目数会是 0，把段落也计一条
      const items = (v.sections || []).reduce((n, s2) => n + (s2.items || []).length, 0)
        + (v.prose || []).length;
      if (items) sum.appendChild(el("span", "rel-count", items + " 条改动"));
      row.appendChild(sum);

      const body = el("div", "rel-body");
      (v.sections || []).forEach((sec) => {
        if (sec.title) body.appendChild(el("h4", null, sec.title));
        const ul = el("ul");
        (sec.items || []).forEach((t) => ul.appendChild(el("li", null, t)));
        body.appendChild(ul);
      });
      (v.prose || []).forEach((t) => body.appendChild(el("p", "rel-prose", t)));
      row.appendChild(body);
      list.appendChild(row);
    });
    return (versions || []).length;
  }

  function renderAbout(version) {
    const box = $("aboutVersion");
    if (!box) return;
    const text = String(version || "").trim();
    if (!text) return;
    box.textContent = /^\d/.test(text) ? "v" + text : text;
  }

  function loading(on, text) {
    const box = $("loading");
    if (text) $("loadingText").textContent = text;
    box.hidden = !on;
  }

  // ---------------------------------------------------------------- 任务进度
  // 所有"要等一会儿"的事都走这里：一行一个任务，左边写清在做什么，下面是进度条。
  // 做成可堆叠，是因为它们真的会同时发生（分析时可能正在重建曲库索引，
  // 同时又在补音频）。以前各弹各的：顶上一条细线、中间一个转圈、旁边一行小字，
  // 既看不出谁是谁，也说不清哪件事卡住了。
  const taskRows = new Map();
  const taskDone = new Set();

  function taskRow(id) {
    let row = taskRows.get(id);
    if (row) return row;
    const box = $("taskStack");
    if (!box) return null;
    const node = document.createElement("div");
    node.className = "task-row";
    node.innerHTML = '<div class="task-head"><span class="task-label"></span>'
      + '<span class="task-pct"></span></div>'
      + '<div class="pbar"><i></i></div><span class="task-detail"></span>';
    box.appendChild(node);
    box.hidden = false;
    row = {
      node,
      label: node.querySelector(".task-label"),
      pct: node.querySelector(".task-pct"),
      bar: node.querySelector(".pbar"),
      fill: node.querySelector(".pbar > i"),
      detail: node.querySelector(".task-detail"),
    };
    taskRows.set(id, row);
    return row;
  }

  // label 是给人看的事件名（"补音频 · sayobot"），同 id 再调一次就复用它
  function taskStart(id, label) {
    taskDone.delete(id);
    const row = taskRow(id);
    if (!row) return null;
    row.node.classList.remove("is-error");
    row.label.textContent = label || "处理中";
    row.detail.textContent = "";
    row.detail.hidden = true;
    row.pct.textContent = "";
    row.bar.classList.add("is-indeterminate");
    row.fill.style.width = "";
    return row;
  }

  // percent 传数字（0~1）就变成确定进度，传 null 退回"来回跑"；
  // 只传 label / detail 时保持原来的进度形态
  function taskUpdate(id, patch) {
    if (taskDone.has(id)) return;
    const data = patch || {};
    const row = taskRow(id);
    if (!row) return;
    if (data.label) row.label.textContent = data.label;
    if (Object.prototype.hasOwnProperty.call(data, "detail")) {
      row.detail.textContent = data.detail || "";
      row.detail.hidden = !data.detail;
    }
    if (Object.prototype.hasOwnProperty.call(data, "percent")) {
      const pct = data.percent;
      if (typeof pct === "number" && isFinite(pct)) {
        const v = Math.max(0, Math.min(1, pct));
        row.bar.classList.remove("is-indeterminate");
        row.fill.style.width = (v * 100).toFixed(1) + "%";
        row.pct.textContent = Math.round(v * 100) + "%";
      } else {
        row.bar.classList.add("is-indeterminate");
        row.fill.style.width = "";
        row.pct.textContent = "";
      }
    }
  }

  // 结束时先填满再收走；失败时留成红边、写上原因，多看几秒
  function taskEnd(id, opts) {
    const row = taskRows.get(id);
    if (!row) return;
    taskRows.delete(id);
    taskDone.add(id);
    const data = opts || {};
    const wait = data.after || (data.error ? 4000 : 500);
    row.bar.classList.remove("is-indeterminate");
    if (data.error) {
      row.node.classList.add("is-error");
      row.pct.textContent = "失败";
      if (data.label) row.label.textContent = data.label;
      if (data.message) {
        row.detail.textContent = data.message;
        row.detail.hidden = false;
      }
    } else {
      row.fill.style.width = "100%";
      if (row.pct.textContent) row.pct.textContent = "100%";
    }
    setTimeout(() => {
      row.node.remove();
      const box = $("taskStack");
      if (box && !box.children.length) box.hidden = true;
    }, wait);
  }

  // 播放器跳转由 main.js 注入：UI 是纯渲染层，不直接碰播放状态。
  let seekHandler = null;
  // 走势图的数据点。绘制交给 drawChartsForTab：卡片隐藏时 clientWidth 是 0，
  // 这时画出来会被 CSS 拉伸成模糊的一大块。
  let progressPoints = null;

  window.UI = {
    $,
    el,
    clearNode,
    fmtTime,
    fmtSigned,
    fmtPct,
    fmtInt,
    CATS,
    readTheme,
    accAt,
    renderTrack,
    renderLibrary,
    renderHero,
    renderDanChange,
    applyDanChange,
    applySimpleMode, renderHeroText, renderHeroLists,
    renderAdviceList,
    renderMsd,
    applySunnyDan,
    renderPatternShare,
    mapClassText,
    renderCategories,
    renderMeta,
    renderSimilar,
    renderAbout,
    renderReleases,
    renderSections,
    renderJudgeBars,
    renderRawTable,
    renderErrors,
    errorBits,
    flashError,
    toast,
    loading,
    tasks: { start: taskStart, update: taskUpdate, end: taskEnd },
    // 建议里的「跳到 1:12 看这一段」走这里
    drawProgressChart,
    setSeek(fn) { seekHandler = typeof fn === "function" ? fn : null; },
    seekTo(ms) { if (seekHandler) seekHandler(Number(ms) || 0); },
  };
})();
