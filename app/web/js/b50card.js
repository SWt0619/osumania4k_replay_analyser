/* B50 成绩图：把成长页的「综合段位 + 计入评估的 50 局」导出成一张竖图。
 *
 * 按新版 osu!lazer / osu! 粉白双主题绘制：
 *   - 顶部 osu! 强调条 + 几何三角底纹与柔和光晕（替代旧版印刷网格与十字标尺）
 *   - 品牌页头与页面左上角一致（osu!mania + 4K 胶囊徽章）
 *   - 常规 B50 使用 osu! 标志粉主色，LN 专区 B50 自动切为 lazer 天青主色并补齐右侧口径说明卡
 *   - 折算段位达到目标段位的分卡单独高亮（深色用标志粉高亮卡，浅色用星级金卡），99%+ 准确率标金
 *   - 不足 50 局时剩余格子保留斜向 EMPTY 水印
 */
(function () {
  const W = 1240;
  const S = 2;
  const PAD = 64;
  const INNER = W - PAD * 2;
  const FONT = '"Torus", "HarmonyOS Sans SC", "MiSans", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", -apple-system, "Segoe UI", system-ui, sans-serif';

  const COLS = 5;
  const ROWS = 10;
  const GAP = 16;
  const CELL_W = (INNER - GAP * (COLS - 1)) / COLS;
  const CELL_H = 98;
  const ROW_GAP = 10;
  const GRID_TOP = 432;
  const SLOTS = COLS * ROWS;
  const H = GRID_TOP + ROWS * (CELL_H + ROW_GAP) - ROW_GAP + 92;

  const DARK = {
    light: false,
    bg: ["#141017", "#1e1724", "#271d30"],
    glowA: "rgba(255,102,170,0.34)",
    glowB: "rgba(102,204,255,0.20)",
    topBar: ["#ff66aa", "#ff85bc", "#66ccff"],
    triA: "rgba(255,102,170,0.068)",
    triB: "rgba(102,204,255,0.055)",
    triStroke: "rgba(255,102,170,0.18)",
    ringA: "rgba(255,102,170,0.13)",
    ringB: "rgba(102,204,255,0.12)",
    panelFill: "rgba(33,26,40,0.92)",
    panelStroke: "rgba(255,204,230,0.13)",
    panelTop: "#ff66aa",
    pillBg: "rgba(255,102,170,0.18)",
    pillStroke: "rgba(255,102,170,0.45)",
    pillText: "#ff99c8",
    chipFill: "rgba(44,36,53,0.92)",
    chipStroke: "rgba(255,204,230,0.13)",
    cell0: "rgba(43,35,53,0.94)",
    cell1: "rgba(32,25,40,0.94)",
    cellStroke: "rgba(255,204,230,0.11)",
    emptyStroke: "rgba(255,204,230,0.14)",
    emptyText: "rgba(255,204,230,0.14)",
    divider: "rgba(255,204,230,0.12)",
    ink: "#ffffff",
    body: "#f4ecf4",
    dim: "#bcaec4",
    rankBg: "rgba(255,255,255,0.07)",
    rank: "#d8c8e2",
    accent: "#ff66aa",
    accentHi: "#ff99c8",
    gold: "#ffcc22",
    track: "rgba(255,255,255,0.10)",
    bar0: "#ff66aa",
    bar1: "#ffcc22",
    // 折算段位够到目标：osu! 标志粉透明高亮卡
    hitTop: "rgba(255,102,170,0.34)",
    hitBottom: "rgba(255,102,170,0.14)",
    hitStroke: "rgba(255,102,170,0.72)",
    hitInk: "#ffeaf4",
    hitDim: "rgba(255,224,240,0.86)",
    goldOnHit: "#ffd647",
  };

  // 浅色：跟界面的「osu! 粉白浅色」主题一致
  const LIGHT = {
    light: true,
    bg: ["#fffafc", "#fdf0f6", "#f7e3ee"],
    glowA: "rgba(255,102,170,0.26)",
    glowB: "rgba(102,204,255,0.16)",
    topBar: ["#e64590", "#ff66aa", "#38bdf8"],
    triA: "rgba(255,102,170,0.095)",
    triB: "rgba(28,146,216,0.07)",
    triStroke: "rgba(214,72,138,0.18)",
    ringA: "rgba(214,72,138,0.14)",
    ringB: "rgba(28,146,216,0.15)",
    panelFill: "rgba(255,255,255,0.92)",
    panelStroke: "rgba(214,72,138,0.18)",
    panelTop: "#e64590",
    pillBg: "rgba(230,69,144,0.12)",
    pillStroke: "rgba(230,69,144,0.38)",
    pillText: "#cf2f7b",
    chipFill: "rgba(253,244,249,0.95)",
    chipStroke: "rgba(214,72,138,0.18)",
    cell0: "rgba(255,255,255,0.95)",
    cell1: "rgba(253,244,249,0.90)",
    cellStroke: "rgba(214,72,138,0.18)",
    emptyStroke: "rgba(214,72,138,0.22)",
    emptyText: "rgba(214,72,138,0.22)",
    divider: "rgba(214,72,138,0.16)",
    ink: "#2a1a25",
    body: "#3d2434",
    dim: "#7d586e",
    rankBg: "rgba(214,72,138,0.10)",
    rank: "#8b3b64",
    accent: "#e64590",
    accentHi: "#cf2f7b",
    gold: "#c07d00",
    track: "rgba(214,72,138,0.14)",
    bar0: "#e64590",
    bar1: "#f0a500",
    // 够到目标的卡：星级金底 + 深金描边
    hitTop: "rgba(255,212,92,0.68)",
    hitBottom: "rgba(255,192,62,0.46)",
    hitStroke: "rgba(186,128,10,0.58)",
    hitInk: "#6b4500",
    hitDim: "#7a4a20",
    goldOnHit: "#7b5200",
  };

  // LN 专区覆盖为 lazer 天青主色，与成长页 #panel-progress.is-ln 视觉一致
  function resolvePalette(light, lnMode) {
    const base = light ? LIGHT : DARK;
    if (!lnMode) return base;
    if (light) {
      return Object.assign({}, base, {
        glowA: "rgba(28,146,216,0.22)",
        glowB: "rgba(102,204,255,0.20)",
        topBar: ["#1c92d8", "#38bdf8", "#88f2ff"],
        triA: "rgba(28,146,216,0.085)",
        triB: "rgba(102,204,255,0.08)",
        triStroke: "rgba(28,146,216,0.20)",
        ringA: "rgba(28,146,216,0.15)",
        ringB: "rgba(56,189,248,0.16)",
        panelTop: "#1c92d8",
        pillBg: "rgba(28,146,216,0.12)",
        pillStroke: "rgba(28,146,216,0.38)",
        pillText: "#1677b3",
        accent: "#1c92d8",
        accentHi: "#1677b3",
        bar0: "#1c92d8",
        bar1: "#38bdf8",
        rankBg: "rgba(28,146,216,0.11)",
        rank: "#16689e",
      });
    }
    return Object.assign({}, base, {
      glowA: "rgba(56,189,248,0.30)",
      glowB: "rgba(255,102,170,0.16)",
      topBar: ["#2298e6", "#66ccff", "#88f2ff"],
      triA: "rgba(56,189,248,0.075)",
      triB: "rgba(136,242,255,0.05)",
      triStroke: "rgba(102,204,255,0.20)",
      ringA: "rgba(102,204,255,0.15)",
      ringB: "rgba(56,189,248,0.12)",
      panelTop: "#38bdf8",
      pillBg: "rgba(56,189,248,0.18)",
      pillStroke: "rgba(102,204,255,0.45)",
      pillText: "#88e0ff",
      accent: "#38bdf8",
      accentHi: "#66ccff",
      bar0: "#2298e6",
      bar1: "#66ccff",
    });
  }

  let P = DARK;

  function isLightTheme() {
    return document.documentElement.getAttribute("data-theme") === "sakura";
  }

  // 11 段往上每段一个希腊字母后缀：12.4 段 → 12.4 段（β）
  const GREEK = ["α", "β", "γ", "δ", "ε", "ζ", "η"];

  function danText(value) {
    const v = Number(value);
    if (!isFinite(v) || v === 0) return "—";
    const base = v.toFixed(2) + " 段";
    const tier = Math.floor(v);
    if (tier >= 11 && tier <= 17) return base + "（" + GREEK[tier - 11] + "）";
    return base;
  }

  function num(v, digits) {
    if (v === null || v === undefined || !isFinite(Number(v))) return "—";
    return Number(v).toFixed(digits === undefined ? 2 : digits);
  }

  function clipText(ctx, text, maxW) {
    let s = String(text || "");
    if (ctx.measureText(s).width <= maxW) return s;
    while (s.length > 1 && ctx.measureText(s + "…").width > maxW) s = s.slice(0, -1);
    return s + "…";
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  // 空格子里的水印：斜着压一行 EMPTY。字细、字距拉开，只是提醒"这里还空着"，
  // 不能比已填格子的读数更抢眼
  function paintEmptyMark(ctx, cx, cy) {
    const text = "EMPTY";
    const gap = 4.6;
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(-Math.PI / 9);
    ctx.font = "500 14.5px " + FONT;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillStyle = P.emptyText;
    const widths = [];
    for (let i = 0; i < text.length; i += 1) widths.push(ctx.measureText(text[i]).width);
    const total = widths.reduce((a, b) => a + b, 0) + gap * (text.length - 1);
    let x = -total / 2;
    for (let i = 0; i < text.length; i += 1) {
      ctx.fillText(text[i], x, 0);
      x += widths[i] + gap;
    }
    ctx.restore();
  }

  function loadLogo() {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = "/static/img/logo.svg";
    });
  }

  function paintBackground(ctx) {
    const g = ctx.createLinearGradient(0, 0, W * 0.4, H);
    g.addColorStop(0, P.bg[0]);
    g.addColorStop(0.45, P.bg[1]);
    g.addColorStop(1, P.bg[2]);
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);

    let r = ctx.createRadialGradient(180, -100, 20, 180, -100, 920);
    r.addColorStop(0, P.glowA);
    r.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = r;
    ctx.fillRect(0, 0, W, H);

    r = ctx.createRadialGradient(W - 120, H + 80, 20, W - 120, H + 80, 920);
    r.addColorStop(0, P.glowB);
    r.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = r;
    ctx.fillRect(0, 0, W, H);

    // 顶部 osu! 标志渐变细条
    const topBar = ctx.createLinearGradient(0, 0, W, 0);
    topBar.addColorStop(0, P.topBar[0]);
    topBar.addColorStop(0.55, P.topBar[1]);
    topBar.addColorStop(1, P.topBar[2]);
    ctx.fillStyle = topBar;
    ctx.fillRect(0, 0, W, 6);
  }

  // osu!lazer 几何三角底纹与柔和节拍环（与网页端和成绩卡统一视觉语言）
  function paintDecor(ctx) {
    ctx.save();

    function tri(cx, cy, size, fill, stroke) {
      const h = size * 0.866;
      ctx.beginPath();
      ctx.moveTo(cx, cy - h * 0.62);
      ctx.lineTo(cx + size / 2, cy + h * 0.38);
      ctx.lineTo(cx - size / 2, cy + h * 0.38);
      ctx.closePath();
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
    }

    tri(96, 175, 210, P.triA, P.triStroke);
    tri(205, 130, 118, P.triB, null);
    tri(W - 135, 250, 260, P.triA, P.triStroke);
    tri(W - 255, 185, 136, P.triB, null);
    tri(120, H - 150, 320, P.triA, P.triStroke);
    tri(265, H - 80, 170, P.triB, null);
    tri(W - 110, H - 210, 250, P.triB, P.triStroke);
    tri(W - 240, H - 105, 135, P.triA, null);

    // 右上角柔和 osu! 节拍外环
    ctx.strokeStyle = P.ringA;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.arc(W - 56, 36, 195, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([5, 11]);
    ctx.strokeStyle = P.ringB;
    ctx.beginPath();
    ctx.arc(W - 56, 36, 256, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.restore();
  }

  function paintPill(ctx, text, x, y, bg, stroke, color) {
    ctx.save();
    ctx.font = "800 12px " + FONT;
    const tw = ctx.measureText(text).width;
    const pw = tw + 16;
    const ph = 22;
    roundRect(ctx, x, y - 16, pw, ph, 11);
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.1;
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(text, x + 8, y - 1);
    ctx.restore();
    return pw;
  }

  function paintHeader(ctx, logo, data) {
    const SIZE = 54;
    if (logo && P.light) {
      ctx.fillStyle = "rgba(255,255,255,0.82)";
      ctx.beginPath();
      ctx.arc(PAD + SIZE / 2, 46 + SIZE / 2, SIZE / 2 + 4, 0, Math.PI * 2);
      ctx.fill();
    }
    if (logo) ctx.drawImage(logo, PAD, 46, SIZE, SIZE);
    const x = PAD + SIZE + 16;
    ctx.textAlign = "left";
    ctx.fillStyle = P.ink;
    ctx.font = "800 25px " + FONT;
    ctx.fillText("osu!mania", x, 75);
    const titleW = ctx.measureText("osu!mania").width;
    const pillW = paintPill(ctx, "4K", x + titleW + 10, 72, P.pillBg, P.pillStroke, P.pillText);
    if (data.lnMode) {
      paintPill(ctx, "LN 专区", x + titleW + 10 + pillW + 8, 72, P.pillBg, P.pillStroke, P.pillText);
    }

    ctx.fillStyle = P.dim;
    ctx.font = "500 13px " + FONT;
    ctx.fillText(data.lnMode
      ? "回放分析 · LN 专区个人 B50"
      : "回放分析 · 常规个人 B50", x, 99);

    const d = new Date();
    const date = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-"
      + String(d.getDate()).padStart(2, "0");
    ctx.textAlign = "right";
    ctx.fillStyle = P.dim;
    ctx.font = "500 13px " + FONT;
    ctx.fillText("导出于 " + date, W - PAD, 96);
    ctx.textAlign = "left";

    // 平滑 osu! 渐变底线（替代旧版标尺刻度线）
    const lineG = ctx.createLinearGradient(PAD, 0, PAD + INNER, 0);
    lineG.addColorStop(0, P.accent);
    lineG.addColorStop(0.55, P.divider);
    lineG.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = lineG;
    ctx.fillRect(PAD, 128, INNER, 1.5);
  }

  function paintSummary(ctx, data) {
    const overall = data.overall || {};
    const target = data.target || {};
    const skills = data.skills || {};
    const name = (data.profile && data.profile.name) || (data.owner && data.owner.name) || "—";

    // 顶部总览面板：分层卡片 + 顶部 osu! 主题色条（呼应网页版 .pg-hero）
    const panelY = 152;
    const panelH = 252;
    ctx.save();
    roundRect(ctx, PAD, panelY, INNER, panelH, 18);
    ctx.fillStyle = P.panelFill;
    ctx.fill();
    ctx.strokeStyle = P.panelStroke;
    ctx.lineWidth = 1.2;
    ctx.stroke();

    // 卡片顶部色条（裁剪在圆角内）
    ctx.save();
    roundRect(ctx, PAD, panelY, INNER, panelH, 18);
    ctx.clip();
    const topStrip = ctx.createLinearGradient(PAD, 0, PAD + INNER, 0);
    topStrip.addColorStop(0, P.topBar[0]);
    topStrip.addColorStop(0.65, P.topBar[1]);
    topStrip.addColorStop(1, P.topBar[2]);
    ctx.fillStyle = topStrip;
    ctx.fillRect(PAD, panelY, INNER, 4);
    ctx.restore();
    ctx.restore();

    const lx = PAD + 30;
    // 玩家 ID + 左侧主题色短竖条
    ctx.fillStyle = P.accent;
    roundRect(ctx, lx, panelY + 32, 4, 24, 2);
    ctx.fill();
    ctx.fillStyle = P.ink;
    ctx.font = "700 24px " + FONT;
    ctx.fillText(clipText(ctx, name, INNER * 0.48), lx + 14, panelY + 52);

    ctx.fillStyle = P.accentHi;
    ctx.font = "700 12.5px " + FONT;
    ctx.fillText(data.lnMode ? "LN 综合段位" : "综合段位", lx, panelY + 94);

    const dan = overall.visible ? overall.dan : null;
    ctx.fillStyle = P.ink;
    ctx.font = "800 52px " + FONT;
    const text = dan == null ? "样本不足" : danText(dan);
    ctx.fillText(text, lx, panelY + 154);

    ctx.fillStyle = P.dim;
    ctx.font = "500 13px " + FONT;
    const bits = [];
    if (overall.count != null) {
      bits.push((data.fullSessions || 50)
        ? overall.count + " / " + (data.fullSessions || 50) + " 局计入"
        : overall.count + " 局计入");
    }
    if (target.label) bits.push(data.lnMode ? target.label : "目标 " + target.label);
    ctx.fillText(bits.join("  ·  "), lx, panelY + 188);

    // 进度条：目标差值越大条越短，和页面上那条一致
    const barW = 470;
    const barY = panelY + 210;
    ctx.fillStyle = P.track;
    roundRect(ctx, lx, barY, barW, 10, 5);
    ctx.fill();
    const p = Math.min(1, Math.max(0, Number(target.progress || 0)));
    if (p > 0) {
      const g = ctx.createLinearGradient(lx, 0, lx + barW, 0);
      g.addColorStop(0, P.bar0);
      g.addColorStop(1, P.bar1);
      ctx.fillStyle = g;
      roundRect(ctx, lx, barY, Math.max(10, barW * p), 10, 5);
      ctx.fill();
    }

    // 右侧：常规 B50 画 2×2 分练法卡；LN 专区画口径说明卡，避免右侧空出一大块
    const chipW = 204;
    const chipH = 74;
    const cx0 = PAD + INNER - 30 - chipW * 2 - 14;
    const cy0 = panelY + 46;
    if (!data.lnMode) {
      const keys = ["jack", "tech", "speed", "stamina"];
      const accColors = [P.accent, "#ffcc22", "#66ccff", "#55dd88"];
      keys.forEach((key, i) => {
        const s = skills[key] || {};
        const x = cx0 + (i % 2) * (chipW + 14);
        const y = cy0 + Math.floor(i / 2) * (chipH + 14);
        ctx.fillStyle = P.chipFill;
        roundRect(ctx, x, y, chipW, chipH, 12);
        ctx.fill();
        ctx.strokeStyle = P.chipStroke;
        ctx.lineWidth = 1;
        ctx.stroke();

        // 左侧小色条呼应 osu! 卡片锚点
        ctx.fillStyle = accColors[i];
        roundRect(ctx, x + 12, y + 16, 3, 14, 1.5);
        ctx.fill();

        ctx.fillStyle = P.dim;
        ctx.font = "600 12px " + FONT;
        ctx.fillText(s.label || key, x + 22, y + 27);
        ctx.fillStyle = P.ink;
        ctx.font = "800 22px " + FONT;
        ctx.fillText(s.dan == null ? "—" : num(s.dan, 2) + " 段", x + 14, y + 58);
      });
    } else {
      const boxW = chipW * 2 + 14;
      const boxH = chipH * 2 + 14;
      ctx.fillStyle = P.chipFill;
      roundRect(ctx, cx0, cy0, boxW, boxH, 14);
      ctx.fill();
      ctx.strokeStyle = P.pillStroke;
      ctx.lineWidth = 1.1;
      ctx.stroke();

      ctx.fillStyle = P.accentHi;
      ctx.font = "700 13px " + FONT;
      ctx.fillText("LN / Hybrid 专区口径", cx0 + 22, cy0 + 36);

      ctx.fillStyle = P.ink;
      ctx.font = "700 19px " + FONT;
      ctx.fillText("Score V2 · 97% 过段基准", cx0 + 22, cy0 + 70);

      ctx.fillStyle = P.dim;
      ctx.font = "500 13px " + FONT;
      ctx.fillText("· 仅收录长条与混合谱面，同图取最高折算", cx0 + 22, cy0 + 104);
      ctx.fillText("· V2 准确率 91% 起入榜，单局上下限 ±1.5 段", cx0 + 22, cy0 + 130);
    }
  }

  // targetDan 是「目标」那一档的数值；折算段位够到它的分卡单独换底
  function paintCell(ctx, p, rank, x, y, targetDan) {
    const value = Number(p.value);
    const hit = targetDan !== null && targetDan !== undefined && isFinite(value)
      && value >= targetDan - 1e-9;

    const g = ctx.createLinearGradient(x, y, x, y + CELL_H);
    g.addColorStop(0, hit ? P.hitTop : P.cell0);
    g.addColorStop(1, hit ? P.hitBottom : P.cell1);
    roundRect(ctx, x, y, CELL_W, CELL_H, 12);
    ctx.fillStyle = g;
    ctx.fill();
    ctx.strokeStyle = hit ? P.hitStroke : P.cellStroke;
    ctx.lineWidth = hit ? 1.25 : 1;
    ctx.stroke();

    // 达标卡或前 5 名左侧加一道细强调边
    if (hit || rank <= 5) {
      ctx.save();
      roundRect(ctx, x, y, CELL_W, CELL_H, 12);
      ctx.clip();
      ctx.fillStyle = hit ? P.hitStroke : P.accent;
      ctx.fillRect(x, y, 3.5, CELL_H);
      ctx.restore();
    }

    // 名次胶囊
    const rankStr = "#" + String(rank).padStart(2, "0");
    ctx.font = "800 10px " + FONT;
    const rw = ctx.measureText(rankStr).width + 10;
    roundRect(ctx, x + 12, y + 11, rw, 17, 6);
    ctx.fillStyle = hit ? (P.light ? "rgba(186,128,10,0.16)" : "rgba(255,255,255,0.14)") : P.rankBg;
    ctx.fill();
    ctx.textAlign = "left";
    ctx.fillStyle = hit ? P.hitInk : P.rank;
    ctx.fillText(rankStr, x + 17, y + 23);

    // 折算段位（右上，最重要的一项）
    ctx.textAlign = "right";
    ctx.fillStyle = hit ? P.hitInk : P.ink;
    ctx.font = "800 17.5px " + FONT;
    ctx.fillText(num(p.value, 1), x + CELL_W - 13, y + 26);

    // 曲名
    ctx.textAlign = "left";
    ctx.fillStyle = P.body;
    ctx.font = "600 12.5px " + FONT;
    ctx.fillText(clipText(ctx, p.title || "—", CELL_W - 26), x + 13, y + 58);

    // 难度 + 准确率；99% 以上用星级金标出来
    ctx.fillStyle = hit ? P.hitDim : P.dim;
    ctx.font = "500 10.5px " + FONT;
    ctx.fillText(clipText(ctx, p.difficulty || "", CELL_W - 80), x + 13, y + 80);
    const acc = Number(p.acc);
    const golden = isFinite(acc) && acc > 99;
    ctx.textAlign = "right";
    ctx.fillStyle = golden ? (hit ? P.goldOnHit : P.gold) : (hit ? P.hitDim : P.dim);
    ctx.font = (golden ? "700 10.5px " : "500 10.5px ") + FONT;
    ctx.fillText(num(p.acc, 2) + "%", x + CELL_W - 13, y + 80);
    ctx.textAlign = "left";
  }

  function paintEmpty(ctx, x, y) {
    ctx.save();
    ctx.setLineDash([4, 5]);
    ctx.strokeStyle = P.emptyStroke;
    ctx.lineWidth = 1;
    roundRect(ctx, x + 0.5, y + 0.5, CELL_W - 1, CELL_H - 1, 12);
    ctx.stroke();
    ctx.restore();
    paintEmptyMark(ctx, x + CELL_W / 2, y + CELL_H / 2);
  }

  function paintGrid(ctx, data) {
    const plays = (data.overall && data.overall.plays) || [];
    const target = data.target || {};
    const targetDan = (target.dan === null || target.dan === undefined)
      ? null : Number(target.dan);
    for (let i = 0; i < SLOTS; i += 1) {
      const col = i % COLS;
      const row = Math.floor(i / COLS);
      const x = PAD + col * (CELL_W + GAP);
      const y = GRID_TOP + row * (CELL_H + ROW_GAP);
      if (i < plays.length) paintCell(ctx, plays[i], i + 1, x, y, targetDan);
      else paintEmpty(ctx, x, y);
    }
  }

  function paintFooter(ctx, version, lnMode) {
    ctx.fillStyle = P.divider;
    ctx.fillRect(PAD, H - 72, INNER, 1);

    ctx.textAlign = "left";
    ctx.fillStyle = P.dim;
    ctx.font = "500 12px " + FONT;
    ctx.fillText((lnMode ? "LN 专区 · v2 97% 基准  ·  " : "")
      + "osumania4k_replay_analyser by [Crz]Renjie Lan" + (version ? "  ·  v" + version : ""),
      PAD, H - 34);

    ctx.textAlign = "right";
    ctx.fillText("github.com/SWt0619/osumania4k_replay_analyser", W - PAD, H - 34);
    ctx.textAlign = "left";
  }

  // LN 专区导出：把 ln 块当成 overall 用，其余字段沿用成长页那份。
  function lnView(data) {
    const ln = (data && data.ln) || {};
    const value = Number(ln.dan);
    const frac = Number.isFinite(value) ? value - Math.floor(value) : 0;
    return Object.assign({}, data, {
      overall: {
        count: ln.count || 0,
        visible: !!ln.visible,
        dan: ln.dan,
        plays: ln.plays || [],
        preliminary: !!ln.preliminary,
      },
      target: { label: "v2 97% 基准", progress: Math.min(1, Math.max(0, frac)) },
      skills: {},
      fullSessions: ln.fullSessions || 30,
      minSessions: ln.minSessions || 10,
      lnMode: true,
    });
  }

  async function render(data, opts) {
    const options = opts || {};
    const view = options.scope === "ln" ? lnView(data) : data;
    const canvas = document.createElement("canvas");
    canvas.width = W * S;
    canvas.height = H * S;
    const ctx = canvas.getContext("2d");
    ctx.scale(S, S);
    ctx.textBaseline = "alphabetic";

    const logo = await loadLogo();
    // 默认跟界面主题：osu! 粉白浅色导出浅色版，其余导出深色版；LN 专区切为天青主色
    const light = options.light === undefined ? isLightTheme() : !!options.light;
    P = resolvePalette(light, !!view.lnMode);
    paintBackground(ctx);
    paintDecor(ctx);
    paintHeader(ctx, logo, view);
    paintSummary(ctx, view);
    paintGrid(ctx, view);
    paintFooter(ctx, options.version, !!view.lnMode);
    return canvas;
  }

  function playerName(data) {
    const prof = (data && data.profile) || {};
    return prof.player || prof.name || (data && data.owner && data.owner.name) || "玩家";
  }

  function fileName(data, scope) {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const date = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
    const head = scope === "ln" ? "LN_B50_" : "B50_";
    return (head + playerName(data) + "_" + date)
      .replace(/[\\/:*?"<>|]/g, "_").slice(0, 100) + ".png";
  }

  async function save(data, opts) {
    const options = opts || {};
    const canvas = await render(data, options);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("canvas 导出失败");
    const name = fileName(data, options.scope);
    if (window.API && window.API.saveCard) {
      try {
        const res = await window.API.saveCard(blob, {
          kind: "b50",
          id: playerName(data),
          scope: options.scope === "ln" ? "ln" : "",
        });
        if (res && res.ok) return res;
      } catch (e) { /* 退回下载 */ }
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    return { ok: true, dir: "", name: name };
  }

  window.B50Card = { render, save, W, H };
})();
