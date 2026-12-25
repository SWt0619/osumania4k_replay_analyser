"""回放、判定事件、历史迁移、曲库和前端之间的回归约束。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import server
from app.core import (
    analyze,
    attribution,
    beatmap,
    history,
    library,
    match,
    msd,
    osr,
    practice,
    progress,
    replay_store,
    scoring,
)
from tests.helpers import _osu_string, osr_bytes, osu_text


def pair(objects, frames, model="lazer", **kwargs):
    chart = beatmap.parse_osu_text(osu_text(objects))
    return analyze._pair(chart, [], [], frames=frames, model=model, **kwargs)


class Scoring(unittest.TestCase):
    def test_lazer_uses_15_percent_combo_and_85_percent_accuracy(self):
        self.assertEqual(scoring.v2_score(1, 0, lazer=True), 850000)
        self.assertEqual(scoring.v2_score(1, 0, lazer=False), 800000)
        self.assertEqual(scoring.v2_score(0, 1, lazer=True), 150000)

    def test_release_after_body_break_restarts_combo(self):
        m = pair(
            [(1000, 0, 2000), (1200, 1, None), (1700, 1, None)],
            [(1000, 1), (1200, 3), (1220, 1), (1500, 0), (1600, 1), (1700, 3), (1720, 1), (2000, 0)],
        )
        self.assertEqual([e.part for e in m.events("v2")], ["head", "tap", "break", "tap", "tail"])
        self.assertEqual(m.max_combo("v2"), 2)
        self.assertEqual(m.score_v2_parts()["maxCombo"], 2)
        self.assertEqual(m.counts("v2")["meh"], 1)
        self.assertEqual(analyze._combo_breaks(m, mode="v2")[0][0]["t"], 1500)
        self.assertEqual(len(m.ghosts), 0)

    def test_projection_keeps_order_and_unit_count(self):
        m = pair(
            [(1000, 0, 2400), (1100, 1, None), (1250, 2, None)],
            [(1000, 1), (1250, 5), (1270, 1), (2400, 0)],
        )
        self.assertEqual([e.index for e in m.events("v1") if e.result], [1, 2, 0])
        baseline = analyze._projection(m, [], 777777)
        self.assertEqual(baseline["current"], baseline["projected"])
        self.assertEqual(baseline["current"]["score"], scoring.v1_score(["miss", "perfect", "perfect"]))
        feature = SimpleNamespace(note=m.for_mode("v1").notes[1], category="ability")
        fixed = analyze._projection(m, [feature], 777777)
        self.assertGreater(fixed["gain"]["score"], 0)
        self.assertEqual(fixed["projected"]["score"], scoring.v1_score(["great", "perfect", "perfect"]))
        self.assertEqual(fixed["officialScore"], 777777)

    def test_lazer_uses_independent_v1_long_note(self):
        m = pair([(1000, 0, 2000)], [(1000, 1), (1500, 0)])
        self.assertEqual(m.counts("v1")["miss"], 1)
        self.assertEqual(m.accuracy("v2"), 50)
        self.assertEqual(m.max_combo("v2"), 1)

    def test_scale_precedes_floor(self):
        self.assertEqual(beatmap.lazer_windows(8, 1.12)["perfect"], 18.5)
        self.assertEqual(
            match._scaled_windows(beatmap.lazer_windows(8), ["DT"], rate=1.12, half=True)["perfect"], 18.5
        )
        m = pair([(1000, 0, None)], [(1018, 1)], mods=["DT"], rate=1.12)
        self.assertEqual(m.counts("v2")["perfect"], 1)

    def test_late_regrab_excluded_from_ur_and_ghosts(self):
        m = pair([(1000, 0, 2000), (3000, 1, None)], [(1700, 1), (2000, 0), (3000, 2), (3040, 0)])
        self.assertEqual(m.deltas("v2"), [0, 0])
        self.assertIsNone(m.notes[0].press_time)
        self.assertFalse(m.ghosts)
        tap = pair([(1000, 0, None)], [(860, 1)])
        self.assertEqual(tap.notes[0].delta, -140)
        self.assertFalse(tap.deltas("v2"))

    def test_timeline_converges_without_moving_tail_to_head(self):
        m = pair(
            [(1000, 0, 5000), (1500, 1, None), (2000, 2, None)],
            [(1000, 1), (1500, 3), (1540, 1), (2000, 5), (2040, 1), (4900, 0)],
        )
        rows = analyze._timeline(m, 500, mode="v2")["buckets"]
        self.assertEqual(rows[2]["accV1"], 100)
        self.assertEqual(rows[9]["judgements"], 1)
        self.assertGreaterEqual(rows[-1]["t"], 5000)
        self.assertEqual(rows[-1]["ur"], 433)
        self.assertEqual(sum(r["notes"] for r in rows), 3)
        self.assertEqual(sum(r["judgements"] for r in rows), 4)
        tail = analyze._judgement_view(m, "v2").notes[-1]
        self.assertEqual((tail.note_time, tail.error_part, tail.delta), (5000, "tail", -100))
        self.assertEqual(analyze._section_stats(m, mode="v2")[-1]["acc"], 65.57)

    def test_six_grades_are_compared_individually(self):
        m = pair([(1000, 0, 2000)], [(1000, 1), (2000, 0)])
        c = m.counts("v2")
        self.assertTrue(match.compare_with_header(m, c)["exact"])
        self.assertFalse(match.compare_with_header(m, {**c, "perfect": 1, "great": 1})["exact"])
        self.assertFalse(match.compare_with_header(m, {"perfect": 3})["comparable"])
        self.assertEqual(match.compare_with_header(m, {"perfect": 1}, "v2")["mode"], "v1")

    def test_classic_never_invents_a_release(self):
        m = pair([(1000, 0, 2000)], [(500, 0), (2450, 0)], classic=True)
        self.assertEqual(m.counts("classic")["miss"], 2)
        self.assertEqual(m.accuracy("classic"), 0)
        self.assertIsNone(m.for_mode("classic").notes[0].release_delta)

    def test_stable_regrab_preserves_first_key_time(self):
        m = pair([(1000, 0, 2000)], [(1000, 1), (1500, 0), (1700, 1), (2000, 0)], model="stable")
        self.assertEqual(m.for_mode("v2").notes[0].delta, 0)
        self.assertEqual(m.for_mode("v2").notes[0].head_judgement, "perfect")

    def test_rank_is_not_rounded_accuracy(self):
        self.assertEqual(scoring.grade(0.998, {"perfect": 90, "great": 10}), "SS")
        self.assertEqual(scoring.grade(1, {"perfect": 50000, "good": 1}), "S")
        for value, display in [("X", "SS"), ("XH", "SSH"), ("SH", "SH"), ("F", "F")]:
            self.assertEqual(scoring.recorded_rank({"rank": value}), display)

    def test_density_boundary_belongs_to_right_bin(self):
        m = pair([(1000, 0, None)], [(1500, 0)])
        ctx, _ = analyze._build_contexts(m.beatmap)
        bins = [
            {"low": 1, "high": 12, "errorRate": 0.1},
            {"low": 12, "high": 15, "errorRate": 0.8},
            {"low": 15, "high": 15, "errorRate": 1.0},
        ]
        for density, rate in [(11, 0.1), (12, 0.8), (15, 1.0)]:
            ctx[0].density_1s = density
            self.assertEqual(attribution.build_features(m, ctx, bins, "v2")[0].density_bin_err, rate)

    def test_drift_is_strict_and_preserves_strong_rhythm(self):
        objs = [(1000 + i * 250, i % 4, None) for i in range(13)]
        for ds, flag in [([20, 20, 20], False), ([32, 23, 12], False), ([12, 23, 32], True)]:
            frames = [
                (1000 + i * 250 + delta + d, (1 << (i % 4)) if d == 0 else 0)
                for i, delta in enumerate([0] * 9 + ds)
                for d in (0, 30)
            ]
            m = pair(objs, frames)
            ctx, _ = analyze._build_contexts(m.beatmap)
            f = attribution.build_features(m, ctx, [], "v2")[-1]
            self.assertEqual(f.late_collapse, flag)
        with (
            patch.object(attribution, "_score_rhythm", return_value=(0.8, [])),
            patch.object(attribution, "_score_ability", return_value=(0.4, [])),
        ):
            self.assertEqual(attribution._decide(f, {}).category, "rhythm")


class Storage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.map = self.base / "map.osu"
        self.map.write_bytes(osu_text([(1000 + i * 250, i % 4, None) for i in range(80)]).encode())
        self.md5 = hashlib.md5(self.map.read_bytes()).hexdigest()
        self.frames = [(1000 + i * 250 + t, 0 if t else 1 << (i % 4)) for i in range(80) for t in (0, 50)]
        for obj, attr, value in [
            (history, "db_path", lambda: str(self.base / "history.db")),
            (history, "configured_player", lambda *args: "P"),
            (library, "get_library", lambda *args, **kw: None),
            (server, "_refresh_library", lambda: None),
            (server, "SESSIONS", server.SessionStore()),
            (server, "_resolve_media", lambda *args: ("", "", {})),
            (replay_store, "ARCHIVE_DIR", str(self.base / "replays")),
            (analyze, "_MSD_CACHE", {}),
            (analyze, "_MSD_CACHE_PATH", ""),
            (msd, "available", lambda: (True, "")),
            (msd, "calc", lambda b: msd.MsdResult(len(b.objects), {}, len(b.objects))),
        ]:
            p = patch.object(obj, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def make_play(self, name="play", key="a" * 32, frames=None, **opts):
        body = osr_bytes(
            self.frames if frames is None else frames,
            beatmap_md5=opts.pop("digest", self.md5),
            player="P",
            **opts,
        )
        path = self.base / (name + ".osr")
        path.write_bytes(body.replace(_osu_string("replaymd5" * 4), _osu_string(key), 1))
        return str(path)

    def save(self, src, chart=None):
        return server._analyze_and_store(src, str(chart or self.map), None)

    def test_md5_mismatch_cannot_poison_actual_map(self):
        other = self.base / "wrong.osu"
        other.write_bytes(osu_text([(1000, 0, None)]).encode())
        f = self.make_play()
        wrong = self.save(f, other)
        self.assertTrue(wrong["historySkipped"])
        self.assertFalse(Path(replay_store.archive_path("a" * 32)).exists())
        self.assertEqual(self.save(f)["msd"]["rows"], 80)
        self.assertEqual(history.get("a" * 32)["msd"], 80)

    def test_truncated_preview_does_not_claim_identity(self):
        f = self.make_play(frames=self.frames[:80], truncated=True)
        preview = self.save(f)
        self.assertTrue(preview["truncated"])
        self.assertTrue(preview["historySkipped"])
        self.assertIsNone(history.get("a" * 32))
        self.assertFalse(Path(replay_store.archive_path("a" * 32)).exists())
        self.assertFalse(replay_store.save("a" * 32, f))
        self.assertTrue(self.save(self.make_play("full"))["historyNew"])
        self.assertEqual(history.get("a" * 32)["accuracy"], 100)

    def test_old_partial_is_replaced_by_full_version(self):
        key = "a" * 32
        old = self.make_play(frames=self.frames[:80], truncated=True)
        dst = Path(replay_store.archive_path(key))
        dst.parent.mkdir()
        shutil.copyfile(old, dst)
        history.record(
            {
                "ok": True,
                "replay": {"replayMd5": key, "beatmapMd5": self.md5},
                "summary": {"accuracy": 50},
                "mapClass": {"group": "rc"},
            }
        )
        history.update_dan_value(key, 8.5)
        before = history.get(key)
        self.save(self.make_play("complete"))
        after = history.get(key)
        self.assertFalse(osr.parse_osr(str(dst)).truncated)
        self.assertEqual((after["accuracy"], after["accuracy_v2"]), (100, 100))
        for field in ("id", "recorded_at", "dan_value"):
            self.assertEqual(before[field], after[field])

    def test_zero_hash_and_malformed_hash_use_the_file_key(self):
        for key in ("0" * 32, "", "not-a-valid-md5"):
            f = self.make_play("first", key=key)
            g = self.make_play("second", key=key, frames=self.frames[:-2])
            a, b = self.save(f), self.save(g)
            self.assertNotEqual(a["replay"]["key"], b["replay"]["key"])
            for origin, item in [(f, a), (g, b)]:
                ident = item["replay"]["key"]
                self.assertEqual(osr.read_replay_key(origin)[0], ident)
                self.assertTrue(Path(replay_store.find(ident)).is_file())
                self.assertIsNotNone(history.get(ident))

    def test_line_endings_match_but_content_changes_do_not(self):
        h = beatmap.compute_md5_variants(str(self.map))["crlf"]
        d = self.save(self.make_play(digest=h))
        self.assertEqual(d["beatmapMatch"], "lineEndings")
        self.assertFalse(d["md5Mismatch"])
        self.assertTrue(d["historyNew"])

    def test_large_index_restart_rename_and_stale_hit(self):
        folder = self.base / "songs"
        folder.mkdir()
        for i in range(200):
            (folder / f"{i}.osu").write_bytes(osu_text([(1000 + i, 0, None)]).encode())
        cache = str(self.base / "index.json")
        with patch.object(library.Library, "_sources", lambda self, r: [(r, False)]):
            old = library.Library()
            old.build(str(folder), cache_path=cache)
            source = folder / "0.osu"
            digest = beatmap.compute_md5_variants(str(source))["raw"]
            target = source.rename(folder / "renamed.osu")
            new = library.Library()
            new.build(str(folder), cache_path=cache)
            self.assertEqual(Path(new.find(digest).path), target)
            target.write_bytes(osu_text([(1111, 1, None)]).encode())
            self.assertIsNone(new.find(digest))
            self.assertIsNotNone(new.find(beatmap.compute_md5_variants(str(target))["raw"]))

    def test_mode_and_exact_keys_required(self):
        text = self.map.read_text(encoding="utf8")
        for src, dest in [
            ("Mode: 3", "Mode: 0"),
            ("Mode: 3", ""),
            ("CircleSize:4", "CircleSize:4.4"),
            ("CircleSize:4", ""),
        ]:
            self.map.write_text(text.replace(src, dest), encoding="utf8")
            with self.assertRaises(analyze.AnalyzeError):
                analyze.analyze_chart(str(self.map))

    def test_ln_uses_v2_only_and_intro_has_negative_levels(self):
        song = {"map_class": "hybrid", "ln_dan_value": 10, "accuracy": 91.35}
        self.assertEqual(progress.evaluate([song])["ln"]["noAccuracyV2"], 1)
        self.assertIsNone(progress.ln_play_value({**song, "accuracy_v2": 90.08}))
        table = progress.evaluate([{**song, "accuracy_v2": 97}])["ln"]
        self.assertEqual((table["plays"][0]["acc"], table["plays"][0]["value"]), (97, 10))
        rows = [
            {"map_class": "rc", "accuracy": 99, "dan_value": -2, "beatmap_md5": str(i)} for i in range(25)
        ]
        self.assertTrue(progress.evaluate(rows)["overall"]["visible"])
        self.save(self.make_play())
        self.assertTrue(history.update_dan_value("a" * 32, -2))
        self.assertEqual(history.get("a" * 32)["dan_value"], -2)

    def test_progress_only_counts_prior_plays_of_same_player(self):
        for i in range(15):
            history.record(
                {
                    "ok": True,
                    "replay": {
                        "replayMd5": str(i),
                        "beatmapMd5": self.md5,
                        "date": f"2026-01-01 12:00:{i:02d}",
                        "player": "P" if i != 12 else "Q",
                    },
                }
            )
        found = history.same_beatmap(
            self.md5,
            1,
            owner="P",
            strict_player=True,
            limit=10,
            before="2026-01-01T12:00:13",
            exclude_key="13",
        )
        self.assertEqual((len(found), found[0]["total"]), (10, 12))
        self.assertEqual(found[-1]["at"], "2026-01-01T12:00:11")

    def test_session_ids_are_independent_of_clock(self):
        store = server.SessionStore()
        with patch("time.time", return_value=1), patch("time.time_ns", return_value=1000000000):
            a, b = (store.create({"value": i}, "", "") for i in range(2))
        self.assertNotEqual(a, b)
        self.assertEqual(store.get(a)["analysis"]["value"], 0)

    def test_refresh_advice_preserves_selected_mode(self):
        data = self.save(self.make_play(version=30000019))
        req = {"session": data["session"], "label": "Reform 8 mid", "mode": "v2"}
        api = SimpleNamespace(
            _read_body=lambda: json.dumps(req).encode(),
            _session=server.SESSIONS.get,
            _json=lambda value: value,
            _error=lambda message, *args: {"error": message},
        )
        res = server._PracticeMixin.report_advice(api)
        self.assertEqual(res["mode"], "v2")
        self.assertIn("v2", res["paragraphs"][0])
        req["mode"] = "classic"
        self.assertIn("error", server._PracticeMixin.report_advice(api))

    def test_slice_preserves_type_flags(self):
        for size in [0, 1, 19, 20]:
            s = osu_text([(4000 - size, 0, 4300), (5800, 1, None)]).replace(",128,", ",132,")
            item = practice.cut(s, 3100, 3999, 1.0)
            obj = item["text"].split("[HitObjects]")[-1].strip().splitlines()[0].split(",")
            self.assertEqual(int(obj[3]), 5 if size < 20 else 132)
            if size < 20:
                self.assertEqual(obj[5], "0:0:0:0:")


@unittest.skipUnless(shutil.which("node"), "前端回归需要 Node.js")
class BrowserFunctions(unittest.TestCase):
    def test_frontend(self):
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("logic_ui.cjs"))],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
