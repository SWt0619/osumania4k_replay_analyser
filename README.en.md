# osumania4k_replay_analyser

**English** | [中文](README.md)

A fully offline osu!mania 4K replay analyser. Drop in an `.osr` to see per-hit timing, mistake attribution, pattern breakdown and concrete advice; or drop in a single `.osu` to inspect difficulty. Your replays and beatmaps are never uploaded anywhere.

Windows only. Reads replays exported by both Stable and Lazer. The portable build ships its own Python runtime.

---

## Features

### Analysing a play

- **Per-hit error**: every keypress frame is matched against the notes, giving the millisecond offset of each hit, its per-column distribution, and the overall UR.
- **Faithful judgement**: MAX / 300 / 200 / 100 / 50 / MISS are decided with the official mania hit windows, and the rules follow the client that recorded the replay — stable is replayed frame by frame through the game's own state machine, lazer uses its own windows and press-attribution rule. The distribution matches the game's own record almost note for note: all 36 stable replays tested are identical, 77 of 118 lazer replays match exactly, and every accuracy gap stays within 0.12 points.
- **Mistake attribution**: every miss is assigned one of four causes (beyond your ability / weak rhythm sense / distraction / random slip), with the scoring behind it and the secondary cause.
- **Pattern classification**: 14 pattern types such as stream, jumpstream, handstream, jack, trill and anchor (some calls are still being tuned — see Notes).
- **Overall assessment**: official osu! grade, a one-line verdict, per-section performance, left vs right hand, your most costly pattern, this chart's density inflection point, and what fixing the easy mistakes would get you.
- **Simple report**: replays at dan Reform 3 or below only get the overview, the chart difficulty, a short highlights / weak-points pair and a few suggestions. The lists stick to accuracy, UR, combo and offset — things you can feel in your hands — while the suggestions are chosen by score (99%+ sends you two dan up, 95–99% is about consistency, below that is about hit sounds and scroll speed). The per-note tabs are collapsed.
- **Similar beatmap suggestions**: five maps with the closest pattern mix and the closest dan, with the dan gap and one-click download.

### Watching and listening

- **Replay along with the song**: play the beatmap audio against falling notes, with 0.5×–1.5× speed (time axis only — the fall speed stays as set), "mistakes only", two replays side by side, and click-a-mistake-to-see-why.
- **Hit sounds**: every hit can be heard while the replay plays. Switch between "as charted" (sounds at the time the map asks for) and "as played" (sounds when you actually pressed), with volume up to 300% — early and late hits become audible instead of something you have to squint at.
- **Hit effect**: a column-wide block lights up just below the judgement line, so you can tell which lane it was and how far off, instead of a full-screen flash.
- **Share cards** use the recorded rank and maximum combo when available in the original scoring mode. Converted grades are labelled on the card. PNGs are saved in `card/`.
- **Switchable scoring**. Import selects the native mode. Each view has its own judgement sequence, offsets, error list and evaluation. Switching modes requires no re-upload.
- **History upgrades**. Reimport a complete replay to refresh its stored results. LN rankings wait for V2 accuracy when an older record lacks it. Incomplete or mismatched uploads are preview only.

### Practice

- **Play along in the browser**: hit “Play along” on the replay page and play the chart with your keyboard. Keys are rebindable (D/F/J/K by default), scroll speed steps in 25 ms, and the hit windows follow the chart's OD just like the game. A three-second countdown starts the run; hit notes vanish immediately, key presses play a hit sound, and a colour-coded dot pops above the centre of the screen. Leaving the run shows accuracy, the six judgement counts and max combo. Only available at dan Reform 4 or below.
- **Rate-sliced charts**: one click on a suggestion builds a practice chart — the weak section is expanded out to the nearest whole bar, a 3-second lead-in is added, the audio is slowed with it, and the result is exported as an `.osz` you can merge into the original set. Difficulties carry a `Slice` / `Rate` prefix so you can delete them in bulk later. Rates depend on your dan: 0.9× only up to Reform 10, 0.95× and 0.9× from Alpha to Gamma, 0.96× and 0.92× above Delta, each with its own estimated dan.
- **Speed-up practice**: at 98.5%+ V1 accuracy you get the opposite — the whole chart at 1.1× up to Reform 10, 1.05× and 1.1× from Alpha to Gamma, and only 1.05× above Delta. Slow-down and section drilling are no longer suggested in that case.
- **Improvement advice**: at most three items, same-category ones merged into one, and clicking the timestamp jumps the replay to that section.

### Tracking progress

- **Growth page**: converts every saved play into a dan value and estimates how far you are from the next rank. Open the top 50 and click any cell to jump back to that play's analysis; if the replay file is gone it says so.
- **LN tab**: the growth page switches between the regular top 50 and an LN tab. LN and Hybrid plays use a different accuracy scale, so they stay out of the regular list; the LN tab scores them with score v2 (97% is neutral, 91% is the floor, ±1.5 dan cap) and has its own colors.
- **Dan change**: after each import a small card joins the badges on the overview card of that run, showing how far your overall dan moved — a green card when it goes up, red when it goes down, with the before/after values. It stays hidden while the growth page does not have enough plays to show a dan at all.
- **B50 export**: one click turns the overall dan and the 50 counted plays into a portrait image; plays above 99% accuracy are shown in gold, plays whose converted dan reaches the target get their own highlight, empty slots are dashed boxes with a thin diagonal EMPTY, and the export follows the osu! dark / light UI theme. The image is saved to the `card/` folder next to the app as `B50_player_date` (or `LN_B50_player_date` for the LN tab).
  - **Overall top 50**: one play per chart (no repeat counting), then the best 50 plays are converted (chart dan + accuracy offset) and averaged with the weight peaked slightly above the middle. 96% V1 accuracy is the pass line; anything below 91% is excluded.
  - **Per-skill top 10**: jack / tech / speed / stamina each get their own estimate from their best 10 plays.
  - **One dan scale**: up to 10 dan it steps by one; above that Alpha = 11, Beta = 12, Gamma = 13, and so on. With the Malody scale selected, the summary shows Malody's own rank (e.g. Extra 4) and the bar fills toward the next rank, while the converted Reform value stays as a reference.
  - Dan charts and other maps without a dominant pattern only count towards the overall top 50, never towards a per-skill top 10 — rating "jack" off a dan chart means nothing.

### Everything else

- **Release notes in the app**: the About page lists every version's changes, newest first, collapsed per version. It reads `CHANGELOG.md` directly, so it cannot drift from the real release.
- **Chart-only mode**: import a `.osu` without a replay to see MSD, estimated dan, dominant class and pattern breakdown.
- **Quick import**: press `Alt + F5` after a play and the analyser finds the replay you just exported — no folder digging, no dragging. The hotkey can be changed or cleared in Settings.
- **Difficulty and dan**: MinaCalc gives the MSD score and a seven-axis radar. Dan is picked by chart type: RC charts try Roxy (numeric 11–17) first, fall back to Azusa, then Sunny; hold-heavy charts keep the Sunny LN scale and report both as `RC dan || LN dan`. The card shows which estimator was used, and DT / HT are evaluated at the density you actually played.
- **Audio fetched only when missing**: beatmaps downloaded only through lazer have no local audio, so the analyser reads the set id from the `.osu`, fetches the `.osz` once from a mirror, keeps only the audio and caches it. While it downloads, a “fetching audio” progress row appears in the top-right corner with the bytes received and the current stage.
- **Cache management**: the settings page shows how much the fetched audio, upload chunks and analysis temp files take, and clears each of them on demand. Fragments left by an interrupted download are removed at startup, so nobody has to dig through `_cache` by hand.
- **Random chart finder**: pick a normal or LN dan plus a pattern type, get 8 charts within ±1 dan; click a cover to download the `.osz`.
- **Anchor metric**: separate scores for stack and cut patterns, with rank (Nth of how many charts), coverage, average chain and longest chain. The two scales are different, so only compare within one class.
- **Local replay search**: filter the `_replays` folder by filename on the import page.
- **Update check**: the About page compares the local version with the latest GitHub release.
- **Local and portable**: listens on `127.0.0.1` only, and the portable build ships its own Python runtime.

> The heuristics here were derived from 160 replays by a few dozen players. That sample may be small — suggestions for improving it are welcome.

## Getting started

### Portable zip (recommended)

1. Go to [Releases](https://github.com/SWt0619/osumania4k_replay_analyser/releases/latest) and download `osumania_replay_analyser-1.10.1-win64.zip`.
2. Extract it anywhere.
3. Double-click `启动分析器.exe`. It starts the server silently, with no window.
4. Your browser opens `http://127.0.0.1:8806/`. If the port is taken, it walks forward to the next free one.
5. Export a replay from the game — both Stable and Lazer work.
6. Drop the `.osr` onto the page. The analyser reads the beatmap MD5 from the replay header and looks it up in your library; if it can't find it, you'll be asked to pick the `.osu` manually or search by title.

### From source

1. Python 3.10+ (Windows x64).
2. In the project root, run `python app\server.py`.
3. Open `http://127.0.0.1:8806/`.
4. Run the tests: `python -m unittest discover -s tests -t .` (stdlib `unittest`, zero third-party dependencies).

The source itself has no third-party dependencies — only the standard library. The bundled runtime under `python\` is only there for the portable build; ignore it when running from source.

## Walkthrough

### Importing a replay

![Importing: welcome page and drop zone](img/1.png)

Click the button to pick an `.osr`, or drag one onto the page. On first launch the analyser tries to locate your osu! install; if it can't, point it at the folder yourself.

In day-to-day use the quicker path is quick import: press `Alt + F5` after a play and the analyser picks up the replay you just exported.

### Overview

![Overview: grade and overall assessment](img/2.png)

![Overview bottom: offset histogram and suggestions](img/3.png)

The play's details and the written assessment, with five similar maps underneath. The offset histogram is the lazer one, with this play's overall bias marked on top.

### Timeline

![Timeline: density, accuracy and UR](img/4.png)

Density, accuracy and UR over the map, plus per-section accuracy and UR. Accuracy below 88% is drawn as bottomed out.

### Mistake analysis

![Mistakes: cause tags and confidence](img/5.png)

Every miss is classified as random slip / distraction / weak rhythm / beyond ability, with a confidence score. Filter by category, or click an entry to jump the replay to that moment. Low-confidence mistakes can be hidden in one click.

### Replay

![Replay: what happened around a miss](img/6.png)

Step through what happened around each mistake. The dark red bar in the lower half of each lane is that lane's average offset.

The hit-sound controls sit in the settings card below "Now" on the right: "as charted" plays at the time the map asks for, "as played" plays when you actually pressed. Overlay the two and early/late becomes audible. Hit-sound volume goes up to 300%; music stays at 100%. Scroll speed, audio offset and volume live in the same card, which is why the track can use the full height.

The playback frame-rate cap is configurable in Settings (30 / 60 / 90 / 120 / 180 / 240 fps or unlimited, default 120); if the machine can't keep up it drops one step automatically. Play-along uses the same cap, so a 144 / 240 Hz screen doesn't redraw the track for nothing.

“Play along” in the top-right corner turns the current chart into something you can play right there: a three-second countdown, then the stable hit windows derived from the chart's OD. Hit notes disappear immediately and a colour-coded dot pops above the centre of the screen (white MAX / yellow 300 / green 200 / blue 100 / purple 50 / red MISS). Keys and scroll speed (25 ms steps) live in the settings card on the right; leaving the run reports accuracy, the six judgement counts and max combo. Play-along is only available at dan Reform 4 or below.

![Replay comparison: two runs side by side](img/7.png)

Load a second `.osr` (same beatmap) to compare yourself against another player or another run of your own.

### Difficulty analysis

![Difficulty: MSD radar and dan scale](img/8.png)

A `.osu` alone is enough: MSD, the seven-axis radar, estimated dan, dominant class and pattern mix.

Hold-heavy charts get two dan values, e.g. `Reform 5 mid/high || LN 6 low` — the left one from regular patterns, the right one from holds. DT / HT shifts the estimate accordingly.

### Detailed data

![Details: per-column misses and average offset](img/9.png)

Pattern mix (still being refined — if the chart's BPM is a multiple of the song's real BPM, cut/jack calls can flip), plus per-column miss counts and average offset.

### Random chart finder

![Random chart finder](img/12.png)

For when you want something to play but have nothing specific in mind: pick a **type** (normal / LN), a **dan** and a
**pattern**, and the app draws 8 charts within one dan above and below, sorted by dan.

- **Normal** uses RC dan (Intro 1 – CloverWisp Theta), **LN** uses LN dan (LN 5 – Lnlism LN 17). They are mutually
  exclusive: a long-note map's RC dan and LN dan can differ by several dans, so mixing them picks the wrong charts.
  LN mode only returns maps that are at least half long notes, and the pattern selector is greyed out — an LN map's
  main pattern is the long note anyway.
- The dan is **±1**: pick Reform 6 and you get 5–7, pick LN 7 and you get LN 6–8. Changing any selector re-rolls
  immediately; “roll again” gives a fresh batch under the same filters. If ±1 dan doesn't have 8 charts the app widens
  the range and says how far it went.
- The card shows the dan in the top-left corner and stars in the top-right; below are length, dan name and pattern
  share (long-note share in LN mode). **Clicking the cover downloads the `.osz`** (sayobot mirror; the tooltip also
  lists a nerinyan fallback).

Covers come from the official osu! CDN; offline they fall back to a plain background, filtering and downloads still work.

### Growth

![Growth: how far to the next dan](img/10.png)

Pick your current dan and save it; every replay you import afterwards is recorded automatically. The top card is the overall dan (one play per chart, best 50) with progress to the next rank; below it are jack / tech / speed / stamina, each rated on its own.

Click the overall card to expand a 5×10 grid of all 50 plays, each with title, difficulty, V1 accuracy and the dan it converts to; click a skill card to see the 10 plays that went into it. Hovering a cell explains why a play stayed out of the per-skill list (e.g. "scattered pattern mix, highest Jack 32%").

> Conversion rule: 96% V1 accuracy is the pass line and anything below 91% is excluded; accuracy-to-dan uses an interpolated table rather than a straight line; above Alpha the allowed deviation narrows.

### Settings

![Settings: library paths and quick import](img/11.png)

Library paths, the quick-import hotkey, hit-sound volume, automatic audio fetching, osu! Lazer dark / light theme toggle, mirror latency test and cache management all live here. Paths take effect immediately after saving — no restart.

## Notes

1. **DT / HT / Mirror**: replay frames and beatmap times share one timeline, so offsets need no conversion; UR is divided by the rate, as the game does (custom lazer rates such as DT at 1.35x use 1.35). Mirror replays have their keypress columns flipped back before matching, while per-column stats still use the beatmap's original columns.
2. **Replay and score verification**. The original score is shown in the native view. Details compare reconstructed judgements with the six recorded counts. V1 merges holds, while V2 and Classic score heads and tails separately. Combo breaks are applied when they occur. The timeline follows judgement times and error links point to the corresponding target. Replay precision and client versions may affect reconstruction.
3. **Two different accuracy numbers**: the "hit error" badge is the typical distance from the target (absolute value), while "overall bias" in the text is the signed median (whether you were early or late). With a mix of early and late hits the bias can sit near 0 while every hit is still off by 10 ms or more.
4. **Heuristic attribution**: the four categories overlap in real data (especially ability + rhythm), so every verdict carries a confidence score. When it's low, treat it as "either is possible".
5. **Beatmap version mismatch** (e.g. the map was updated later) means the MD5 won't resolve; the analyser says so under "this analysis".
6. **"Incomplete data / decompression failed"** usually means the `.osr` was dragged in while the game was still writing it. Wait until the game has fully closed and drop it again.
7. **Audio is fetched online when missing**: beatmaps downloaded only through lazer have no local audio. The analyser reads the beatmap set id and fetches the `.osz` once from **[sayobot](https://osu.sayobot.cn)**, falling back to nerinyan and catboy. Only the file named by `AudioFilename` is kept, in `app\_cache\audio\`; the rest is discarded. Requests are serialised, at least 2 seconds apart, and failures are retried after 7 days. **This needs a network connection and sends the set id to the mirror.** To opt out, put `{"autoFetchAudio": false}` in `app\_cache\config.json` — replays exported from lazer will then have no music. The **Cache** block on the settings page shows how much this takes and clears it on demand.
8. **Library not found**: click the library chip in the top-right corner to set it manually. For Stable point at the folder **containing `osu!.exe`** (not `Songs` inside it); for lazer point at the data folder **containing `client.realm` and `files`** (current lazer has no `Songs`; beatmaps live in `files`). A wrong pick says which field is wrong, and saving rescans immediately.
9. **osu!mania 4K only**: other key counts and other modes are rejected.
10. **Only one instance at a time**: running `启动分析器.exe` again opens the existing page and exits instead of starting a second server. Use `停止分析器.exe` to stop it.
11. **Closing the page shuts the server down**: the page pings every 10 seconds; about 8 seconds after the tab closes the process exits (switching windows won't trigger it — the timeout is 75 seconds). Add `--keep-alive` when debugging to keep it running.
12. **Check `crashreport\` first when something breaks**: on "server error" a `crash-日期-时间-pid-指纹.txt` appears next to the program with the version, OS, request, full stack and the last 60 lines of `server.log`. Attach it to an issue (one file per stack, at most 50 kept).
13. **Update check contacts GitHub**: only when the About page is opened or "Check for updates" is clicked; it fetches the latest release and uploads nothing. It won't repeat within 5 minutes, and offline it just reports failure.
14. **Hardware acceleration on, power saving off**: the replay redraws a canvas every frame. If the browser falls back to software rendering, playback drops to single-digit FPS (measured 198 fps → 5 fps on the same machine). Check `chrome://gpu` (`helium://gpu` for Helium): `Compositing` and `Rasterization` should say `Hardware accelerated`. If it says `Software only. Hardware acceleration disabled`, that's the cause.

## Performance and troubleshooting

- **The first launch writes a library index** to `app\_cache\library_index.json`, so it can take a while; later launches reuse it. Newly downloaded maps are picked up automatically on import — no restart needed.
- **Fallback when uploads are blocked**: put the `.osr` in `_replays\`; when the page is blank it lists the folder and clicking a name analyses it server-side, bypassing the upload path. On failure the page also offers "open folder / refresh list / retry".
- **Logs live in `app\_cache\server.log`**: one `[http] … -> status` line per request, plus audio fetching, library indexing and instance detection.

## Layout

```
app/
  server.py            local server (127.0.0.1 only, 8806 upward)
  version.py           the single source of truth for the version
  core/
    osr.py             .osr parsing (header + LZMA frames + key bitmask → press/release)
    beatmap.py         .osu parsing (columns, holds, hit windows)
    match.py           keypress ↔ note matching and judgement
    scoring.py         scores, max combo, rank and progress from judgement events
    mania_engine.py    stable's frame-by-frame judging engine (state machine, hold body, combo ticks)
    lazer_engine.py    lazer's frame-by-frame judging engine (head / tail / body)
    practice.py        rate-sliced charts (bar-aligned cut, audio rate change, osz packing)
    anchor.py          anchor metric (stack / cut scales and percentile table)
    metrics.py         statistics helpers (UR, runs test, CUSUM, bins, quantiles)
    patterns.py        per-note context (density, chords, streams, jacks, subdivisions)
    attribution.py     mistake attribution (scoring + reasons)
    report.py          written assessment and projections
    progress.py        growth: converted dan, overall top 50, per-skill top 10
    msd.py             MSD difficulty (MinaCalc under vendor/)
    dan.py             MSD → dan table (fallback and scale; the main path runs in the front end)
    library.py         beatmap library index (find charts and audio by MD5)
    osu_dirs.py        default osu!/lazer paths
    skin.py            reads osu! skin assets (hold textures, etc.)
    analyze.py         wires everything together into one JSON payload
    recommend.py       similar-beatmap suggestions (dan + pattern mix, from data/)
    finder.py          random map finder (draws a batch by dan + pattern)
    segment_match.py   segment matching helpers (framework; not wired into the UI yet)
    history.py         per-play archive (SQLite)
    replay_store.py    replay archive: finds the .osr behind a top-50 cell by MD5
    release_notes.py   in-app release notes (reads CHANGELOG.md directly)
    audio_fetch.py     fetches audio from mirrors when missing
    quick_import.py    quick import (finds the most recent export)
  web/                 front end (plain JS, no build step)
    js/estimator.js    dan estimation: Sunny → Azusa → Roxy, then the RC/LN scales
    js/hitsound.js     hit sounds (hihat sample + independent volume)
    js/practice.js     rate-sliced charts (rate tiers, build and download)
    js/sharecard.js    share card and B50 export (canvas, follows the UI theme)
    js/download.js     beatmap downloads (server-side parallel ranges, page polls progress)
    js/player.js       replay rendering, hit effect, hit-sound triggering
    audio/hihat.wav    hit-sound sample
    vendor/mma/        third-party algorithms and dan tables (MIT, copied verbatim)
  _cache/              library index, port file, server.log, history.db
python/                bundled Python 3.13 runtime (Windows x64)
tests/                 regression tests (synthetic .osr / .osu, no real library needed)
packaging/             build scripts (portable zip / launcher)
packaging/icon/        icon sources and app.ico (built by make_icon.py)
docs/                  design notes (BPM integer-multiple normalisation)
vendor/minacalc/       MinaCalc (DLL used for MSD)
data/dan_scale.json    dan scale (MSD → dan, fallback and reference)
data/malody_dan.json   measured Malody dan charts (used for Malody conversion)
data/dan_rank.json     dan ordering (Intro 1 … CloverWisp Theta, 105 steps)
data/similar_index.json similar-beatmap pool (~74k 4K difficulties / 16k sets since 2018)
crashreport/           crash reports (local debugging only; not in the repo or the release)
_dataset/              toolchain that rebuilds the data files above
img/                   screenshots used by the READMEs
报告/                  local comparison exports (not shipped)
card/                   exported share cards and B50 images (`seq_title_SV1|SV2_date` / `B50_player_date`)
_replays/              fallback channel: drop replays here and click them on the page
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.

## References

- [ppy/osu](https://github.com/ppy/osu)：hit-window definitions, test replays and the ScoreV1 formula.
- [osumania-replay-analyzer](https://github.com/uuUlazis/osumania-replay-analyzer)：a very rigorous stable/lazer object-reconstruction implementation that greatly improved this project's replay reconstruction accuracy (by [@uuUlazis](https://github.com/uuUlazis)).
- [Etterna](https://github.com/etternagame/etterna)：MinaCalc, used for MSD.
- [sayobot](https://osu.sayobot.cn)：beatmap mirror. Audio is fetched here when missing (Notes #7). Mirrors: [nerinyan](https://nerinyan.moe), [catboy](https://catboy.best).
- [osumania_map_analyser](https://github.com/LeoBlackMT/osumania_map_analyser)：source of the dan estimators. Roxy and Azusa, plus the RC/LN dan scales, are copied verbatim into `app\web\vendor\mma\` (see the README in that folder). Roxy is a 4K RC meta-structure estimator fusing Azusa/Daniel predictions with a Ridge meta-model; Azusa fuses Daniel and Sunny. See the [Roxy](https://github.com/LeoBlackMT/osumania_map_analyser/blob/main/docs/roxy_algorithm.md) and [Azusa](https://github.com/LeoBlackMT/osumania_map_analyser/blob/main/docs/azusa_algorithm.md) docs.
- [Sunny Rework](https://github.com/sunnyxxy/Star-Rating-Rebirth)：Sunny star rating and LN star rating. Roxy / Azusa only handle 4K RC, so hold-heavy charts fall back to Sunny.
- [Daniel](https://thebagelofman.github.io/Daniel/)：Daniel difficulty, one of the inputs to Azusa and Roxy.
- [osumania_estimator](https://github.com/AkutaZehy/osumania_estimator)：some public algorithms borrowed for hold-note judging.
- [Majo no Kakeikan](https://guanjingscene.xyz/)：inspiration for the anchor (stack / cut) metric.
