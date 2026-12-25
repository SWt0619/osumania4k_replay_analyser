"""基础设施：配置读写、静态目录边界、MSD 缓存、单文件报告。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import analyze as analyze_mod  # noqa: E402
from app.core import config_store, json_safe, osu_dirs  # noqa: E402
from app.core.beatmap import parse_osu_text  # noqa: E402
from app.core.report_html import build_report_html, safe_report_name  # noqa: E402
from app.server import _is_under  # noqa: E402
from tests.helpers import osu_text  # noqa: E402


class JsonSafeTest(unittest.TestCase):
    """出口不能写出 Infinity / NaN：浏览器解析不了，后端自己却读得回来。"""

    def test_strict_dump_rejects_non_finite(self):
        with self.assertRaises(ValueError):
            json.dumps({"a": float("inf")}, allow_nan=False)

    def test_dumps_replaces_non_finite_with_null(self):
        text = json_safe.dumps({"a": float("inf"), "b": [float("-inf"), 1.5],
                                "c": {"d": float("nan")}})
        self.assertNotIn("Infinity", text)
        self.assertNotIn("NaN", text)
        got = json.loads(text)
        self.assertIsNone(got["a"])
        self.assertEqual(got["b"], [None, 1.5])
        self.assertIsNone(got["c"]["d"])

    def test_normal_values_pass_through(self):
        text = json_safe.dumps({"a": "中文", "b": [1, 2.5, None, True]})
        self.assertEqual(json.loads(text), {"a": "中文", "b": [1, 2.5, None, True]})


class ConfigStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_cfg_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_file_is_empty(self):
        self.assertEqual(config_store.read(self.tmp), {})

    def test_write_then_read(self):
        config_store.write({"autoFetchAudio": False, "stableDir": "D:/osu"}, self.tmp)
        self.assertEqual(config_store.read(self.tmp)["stableDir"], "D:/osu")

    def test_broken_json_is_empty(self):
        path = config_store.path_of(self.tmp)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(config_store.read(self.tmp), {})

    def test_non_object_json_is_empty(self):
        path = config_store.path_of(self.tmp)
        with open(path, "w", encoding="utf-8") as f:
            f.write("[1, 2]")
        self.assertEqual(config_store.read(self.tmp), {})

    def test_merge_keeps_other_fields_and_removes_named_ones(self):
        config_store.write({"autoFetchAudio": True, "stableDir": "D:/a", "songsRoot": "D:/b"}, self.tmp)
        got = config_store.merge({"lazerDir": "C:/lazer"}, ["songsRoot"], cache_dir=self.tmp)
        self.assertEqual(got["stableDir"], "D:/a")
        self.assertEqual(got["lazerDir"], "C:/lazer")
        self.assertNotIn("songsRoot", got)
        self.assertTrue(config_store.read(self.tmp)["autoFetchAudio"])

    def test_merge_prefers_changes_over_remove(self):
        config_store.write({"k": 1}, self.tmp)
        got = config_store.merge({"k": 2}, ["k"], cache_dir=self.tmp)
        self.assertEqual(got["k"], 2)


class DirInspectTest(unittest.TestCase):
    """稳定版 / lazer 的目录要靠各自的标记区分，不能只看有没有 Songs。

    两个版本都会建一个 Songs 文件夹，早期实现正是因此把 lazer 目录认成了稳定版
    （反过来也一样），用户在设置页填错了也看不出来。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dirs_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, name, files=(), dirs=()):
        root = os.path.join(self.tmp, name)
        os.makedirs(root, exist_ok=True)
        for fn in files:
            open(os.path.join(root, fn), "w", encoding="utf-8").close()
        for d in dirs:
            os.makedirs(os.path.join(root, d), exist_ok=True)
        return root

    def test_lazer_dir_marked_by_realm_or_files(self):
        root = self._make("lazer", files=("client.realm",), dirs=("Songs", "files"))
        self.assertTrue(osu_dirs.inspect_lazer_dir(root)[0])
        # 同一个目录不能同时被当成稳定版
        ok, msg = osu_dirs.inspect_stable_dir(root)
        self.assertFalse(ok)
        self.assertIn("lazer", msg)

    def test_stable_dir_marked_by_exe(self):
        root = self._make("stable", files=("osu!.exe", "osu!.db"), dirs=("Songs", "Replays"))
        self.assertTrue(osu_dirs.inspect_stable_dir(root)[0])
        ok, msg = osu_dirs.inspect_lazer_dir(root)
        self.assertFalse(ok)
        self.assertIn("稳定版", msg)

    def test_only_songs_is_not_lazer(self):
        root = self._make("empty", dirs=("Songs",))
        self.assertFalse(osu_dirs.inspect_lazer_dir(root)[0])
        self.assertFalse(osu_dirs.inspect_stable_dir(root)[0])

    def test_pointing_at_songs_folder_is_allowed_for_lazer(self):
        root = self._make("lazer2", dirs=("Songs",))
        ok, msg = osu_dirs.inspect_lazer_dir(os.path.join(root, "Songs"))
        self.assertTrue(ok, msg)

    def test_missing_path(self):
        self.assertFalse(osu_dirs.inspect_stable_dir(os.path.join(self.tmp, "nope"))[0])
        self.assertFalse(osu_dirs.inspect_lazer_dir(os.path.join(self.tmp, "nope"))[0])
        self.assertFalse(osu_dirs.inspect_stable_dir("")[0])


class StaticBoundaryTest(unittest.TestCase):
    def test_inside_root(self):
        root = os.path.join("C:\\", "app", "web")
        self.assertTrue(_is_under(os.path.join(root, "js", "a.js"), root))
        self.assertTrue(_is_under(root, root))

    def test_sibling_with_same_prefix_is_outside(self):
        root = os.path.join("C:\\", "app", "web")
        self.assertFalse(_is_under(os.path.join("C:\\", "app", "web_evil", "a.js"), root))

    def test_parent_is_outside(self):
        root = os.path.join("C:\\", "app", "web")
        self.assertFalse(_is_under(os.path.join("C:\\", "app", "server.py"), root))

    def test_different_drive_is_outside(self):
        self.assertFalse(_is_under("Z:\\x", "C:\\app\\web"))


class MsdCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_msd_")
        self.path = os.path.join(self.tmp, "msd.json")
        analyze_mod.set_msd_cache_path(self.path)
        self.bm = parse_osu_text(osu_text([(1000 + i * 120, i % 4, None) for i in range(120)]))

    def tearDown(self):
        analyze_mod.set_msd_cache_path("")
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cache_returns_same_object_and_persists(self):
        first = analyze_mod.msd_for("a" * 32, self.bm)
        second = analyze_mod.msd_for("a" * 32, self.bm)
        self.assertIs(first, second)
        if first.get("available"):
            with open(self.path, encoding="utf-8") as f:
                self.assertIn("a" * 32, json.load(f))
        else:
            self.assertIn("error", first)

    def test_concurrent_writes_keep_file_valid(self):
        errors = []

        def work(i):
            try:
                analyze_mod.msd_for("%032d" % i, self.bm)
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        if os.path.isfile(self.path):
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)     # 半截 JSON 会在这里炸
            self.assertIsInstance(data, dict)

    def test_reset_clears_memory(self):
        analyze_mod.msd_for("b" * 32, self.bm)
        analyze_mod.set_msd_cache_path("")
        self.assertEqual(analyze_mod._MSD_CACHE, {})


class ReportHtmlTest(unittest.TestCase):
    def _payload(self):
        bm = parse_osu_text(osu_text([(1000, 0, None), (1200, 1, None)],
                                     title='A "quoted" </script> title'))
        from app.core import patterns
        from app.core.match import match_replay
        from app.core.osr import PressEvent

        match = match_replay(bm, [PressEvent(time=1000, column=0)], [])
        contexts = patterns.build_context(bm)
        blocks = patterns.build_blocks(contexts, bm.keys, [False] * len(contexts))
        patterns.assign_coarse(contexts, blocks)
        return {
            "ok": True,
            "beatmap": {"artist": "A/B", "title": bm.title, "difficulty": "D:1", "notes": 2, "keys": 4},
            "summary": {"accuracy": 50.0, "ur": 0.0, "maxCombo": 1},
            "notes": [{"t": 1, "c": 0, "j": 0, "d": 0, "h": None, "rd": None, "e": 0, "sev": 0, "cat": None},
                      {"t": 2, "c": 1, "j": 5, "d": None, "h": None, "rd": None, "e": 1, "sev": 3, "cat": None}],
            "errors": [],
        }

    def test_html_is_self_contained(self):
        page = build_report_html(self._payload())
        self.assertIn("<!doctype html", page.lower())
        self.assertIn("window.REPORT_DATA", page)
        # 注释里提到 <script src=…> 是正常的（那是用法说明），只看真正的标签
        markup = re.sub(r"/\*.*?\*/", "", page, flags=re.S)
        self.assertNotRegex(markup, r'<script\b[^>]*\bsrc=')
        self.assertNotIn('<link rel="stylesheet"', markup)
        self.assertNotIn("__ASSET_V__", page)

    def test_report_hides_import_and_library_chip(self):
        """报告里不该出现「曲库…」状态条和导入按钮。

        早先按完整 class 字符串替换，页面给 libChip 多挂一个 is-readonly 后就没命中，
        顶栏一直挂着「曲库…」。这里按 id 断言，页面再加 class 也不会漏。
        """
        page = build_report_html(self._payload())
        for element_id in ("emptyState", "btnImport", "libChip"):
            m = re.search(r'<[a-z]+\b[^>]*\bid="%s"[^>]*>' % element_id, page)
            self.assertIsNotNone(m, element_id)
            self.assertIn("hidden", m.group(0), element_id)

    def test_title_is_escaped_in_head(self):
        page = build_report_html(self._payload())
        head = page[page.index("<title>"):page.index("</title>")]
        self.assertNotIn("</script>", head)
        self.assertIn("&", head)

    def test_data_cannot_close_script_tag(self):
        page = build_report_html(self._payload())
        body = page[page.index("window.REPORT_DATA"):]
        self.assertIn("<\\/script>", body)

    def test_safe_report_name_strips_illegal_chars(self):
        name = safe_report_name({"beatmap": {"artist": "A/B|C", "title": "D:E*F"}})
        for ch in '\\/:*?"<>|':
            self.assertNotIn(ch, name)
        self.assertLessEqual(len(name), 60)


if __name__ == "__main__":
    unittest.main()
