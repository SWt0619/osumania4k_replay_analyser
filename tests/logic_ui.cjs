// Run with node tests/logic_ui.cjs. No network or external dependencies.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const load = (name) => fs.readFileSync(path.join(__dirname, "../app/web/js", name + ".js"), "utf8");

const state = { judgeMode: "v2" };
const app = { state };
const rendered = [];
const window = { App: app, UI: { renderHero(data) { rendered.push(data.evaluation.headline); } } };
const pending = [];
const env = vm.createContext({ window, fetch: (_, options) => new Promise((done) => {
  const req = JSON.parse(options.body);
  pending.push({req, resolve: (headline) => done({ok: true, json: async () => ({
    ...req, ok: true, evaluation: {headline, advice: []}
  })})});
}) });
for (const name of ["main.replay", "main.result", "practice"]) vm.runInContext(load(name), env);

// Expose only internal pure helpers in this in-memory copy.
vm.runInContext(load("sharecard").replace("window.ShareCard = {", "window.ShareCard = { officialGrade,"),env);
vm.runInContext(load("main.playalong").replace("  Object.assign(App, {", `
  App.simulate = (notes, frames, od=8) => {
    const byCol = [[],[],[],[]];
    for (const n of buildNotes({notes})) byCol[n.c].push(n);
    pa = {hold:[null,null,null,null],cursor:[0,0,0,0],lastJudged:Array(4).fill(-Infinity),byCol,win:windowsOf(od),
      counts:Object.fromEntries(JUDGES.map(k=>[k,0])),judged:0,combo:0,maxCombo:0};
    let prior = 0;
    for (const [t,mask] of frames) {
      if (prior === mask) advance(t);
      else {
        const col = Math.log2(mask ^ prior);
        (mask & (1 << col) ? press : release)(col,t);
      }
      prior = mask;
    }
    return {counts:pa.counts,maxCombo:pa.maxCombo};
  };
  Object.assign(App, {`),env);

async function test() {
  const view = {judgeMode:"v2",progress:[[1000,0,100],[2500,1,240,220]]};
  const p = app.buildProgress(view);
  assert.equal(app.progressAt(p,999).acc, null);
  assert.equal(app.progressAt(p,2000).acc, 100);
  assert.equal(app.progressAt(p,2000).done,1);
  const end = app.progressAt(p,2500);
  assert.equal(end.done,2);
  assert.equal(end.score,240);
  assert.equal(end.counts[0],1);
  assert.equal(end.counts[1],1);
  assert.equal(end.acc,605/610*100);
  assert.equal(app.progressAt(app.buildProgress(view,true),2500).score,220);
  assert.equal(app.progressAt(app.buildProgress({...view,judgeMode:"v1"}),2500).acc,100);
  const great = app.progressAt(app.buildProgress({judgeMode:"v2",progress:[[1000,1,100]]}),1000);
  assert.ok(Math.abs(100 - great.acc - 500/305) < 1e-9);

  const raw = {session:"s", notes:[{t:1000,c:0,j:0,j2:3,jc:5,d:3}],
    modes:{v1:{timingsByObject:[[3,null,0]]},v2:{timingsByObject:[[4,75,1]]},
      classic:{timingsByObject:[[null,null,0]]}}};
  assert.equal(app.viewOf(raw,"v2").notes[0].rd,75);
  assert.equal(app.viewOf(raw,"classic").notes[0].j,5);
  assert.equal(app.viewOf(raw,"classic").notes[0].d,null);
  assert.equal(raw.notes[0].j,0);
  assert.equal(window.ShareCard.officialGrade({accuracy:97.54,rank:"F"}),"F");
  assert.equal(window.ShareCard.officialGrade({accuracy:99.82,counts:{perfect:1739,great:212}}),"SS");
  assert.equal(window.ShareCard.officialGrade({accuracy:100,counts:{perfect:100000,good:1}}),"S");

  const old = state.data = app.viewOf(raw,"v2");
  const p1 = window.Practice.syncAdvice(old,"Reform 5 mid");
  assert.equal(pending[0].req.mode,"v2");
  state.judgeMode = "v1";
  const latest = state.data = app.viewOf(raw,"v1");
  const p2 = window.Practice.syncAdvice(latest,"Reform 5 mid");
  pending[1].resolve("new");
  await p2;
  pending[0].resolve("stale");
  await p1;
  assert.deepEqual(rendered,["new"]);
  assert.equal(latest.evaluation.headline,"new");
  assert.equal(raw.modes.v2.evaluation,undefined);

  const note = [{t:1000,h:2000,c:0}];
  assert.equal(app.simulate(note,[[1000,1],[2001,1]]).counts.max,0);
  assert.equal(app.simulate(note,[[1000,1],[2001,1],[2500,0]]).counts.meh,1);
  assert.equal(app.simulate(note,[[1000,1],[1900,0]]).counts.good,1);
  assert.equal(app.simulate(note,[[1000,1],[1500,0],[1700,1],[2000,0]]).counts.meh,1);
  assert.equal(app.simulate(note,[[1000,1],[1100,1],[1200,1],[2000,0]]).maxCombo,3);

  // 回归：fmtTimeMs 不再因为 fmtTime 四舍五入进位导致 999ms 显示成 0:01.999
  const uiCtx = vm.createContext({ window: {}, document: { getElementById: () => null }, getComputedStyle: () => null });
  vm.runInContext(load("ui").replace("window.UI = {", "window.UI = { fmtTimeMs,"), uiCtx);
  assert.equal(uiCtx.window.UI.fmtTimeMs(999), "0:00.999");
  assert.equal(uiCtx.window.UI.fmtTimeMs(59999), "0:59.999");
  assert.equal(uiCtx.window.UI.fmtTimeMs(60000), "1:00.000");

  // 回归：分片上传必须发送原始 Uint8Array 字节，不能把 >0x7F 字节按 UTF-8 二次编码破坏
  const sentChunks = [];
  class FakeXHR {
    open(m, url) { this.url = url; }
    setRequestHeader() {}
    send(body) {
      sentChunks.push(body);
      this.status = 200;
      if (this.onload) this.onload();
    }
  }
  const apiCtx = vm.createContext({
    window: {},
    XMLHttpRequest: FakeXHR,
    atob,
    Uint8Array,
    setTimeout,
    fetch: async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) }),
  });
  vm.runInContext(load("api"), apiCtx);
  const rawBytes = new Uint8Array([0x03, 0x80, 0xff, 0x00, 0xfe, 0x5d]);
  await apiCtx.window.API.analyzeUploadChunked(Buffer.from(rawBytes).toString("base64"));
  assert.equal(sentChunks.length, 1);
  assert.ok(sentChunks[0] instanceof apiCtx.Uint8Array);
  assert.deepEqual(Array.from(sentChunks[0]), Array.from(rawBytes));
}

if (process.argv.includes("--frames")) {
  const cases=JSON.parse(fs.readFileSync(0,"utf8"));
  console.log(JSON.stringify(cases.map(c=>app.simulate(c.notes,c.frames,c.od))));
} else {
  test().then(()=>console.log("UI function tests OK")).catch(e=>{console.error(e);process.exitCode=1;});
}
