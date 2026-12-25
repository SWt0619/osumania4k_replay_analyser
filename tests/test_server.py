"""本地服务的传输层：路由、Range、体积上限、会话缓存。"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import server  # noqa: E402
from app.version import __version__  # noqa: E402


class SessionStoreTest(unittest.TestCase):
    def test_create_get_and_audio(self):
        store = server.SessionStore()
        sid = store.create({"ok": True}, "a.mp3", "b.jpg", {"columns": ["n.png"], "lnBody": "l.png"})
        sess = store.get(sid)
        self.assertIsNotNone(sess)
        self.assertEqual(sess["noteImages"], ["n.png"])
        self.assertTrue(store.set_audio(sid, "c.mp3"))
        self.assertEqual(store.get(sid)["audio"], "c.mp3")
        self.assertFalse(store.set_audio("nope", "x"))
        self.assertIsNone(store.get("nope"))

    def test_create_tolerates_empty_skin(self):
        store = server.SessionStore()
        sid = store.create({}, "", "")
        self.assertEqual(store.get(sid)["noteImages"], [])
        self.assertEqual(store.get(sid)["lnBody"], "")

    def test_old_items_are_evicted(self):
        store = server.SessionStore()
        store.TTL_SECONDS = 0
        first = store.create({}, "", "")
        store._items[first]["created"] -= 10
        store.create({}, "", "")
        self.assertIsNone(store.get(first))

    def test_item_cap(self):
        store = server.SessionStore()
        store.MAX_ITEMS = 2
        sids = [store.create({}, "", "") for _ in range(4)]
        self.assertEqual(len(store._items), 2)
        self.assertIsNone(store.get(sids[0]))
        self.assertIsNotNone(store.get(sids[-1]))


class HelperTest(unittest.TestCase):
    def test_parse_json(self):
        self.assertEqual(server._parse_json(b'{"a":1}'), {"a": 1})
        self.assertEqual(server._parse_json(b""), {})
        self.assertIsNone(server._parse_json(b"not json"))
        self.assertIsNone(server._parse_json(b"[1,2]"))
        self.assertIsNone(server._parse_json(b"123"))
        self.assertIsNone(server._parse_json(b'"str"'))

    def test_write_temp_is_unique(self):
        d = tempfile.mkdtemp(prefix="score_up_")
        first = server._write_temp(d, ".osr", b"a")
        second = server._write_temp(d, ".osr", b"a")
        self.assertNotEqual(first, second)
        self.assertTrue(os.path.isfile(first) and os.path.isfile(second))


class _ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.library import Library

        cls.tmp = tempfile.mkdtemp(prefix="score_http_")
        cls.patches = [
            # 别让接口测试去扫本机真实的 osu! 曲库
            mock.patch.object(server, "get_library", lambda root=None, force=False: Library()),
            mock.patch.object(server, "CHUNK_DIR", os.path.join(cls.tmp, "chunks")),
        ]
        for p in cls.patches:
            p.start()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in cls.patches:
            p.stop()

    def request(self, method, path, body=None, headers=None, timeout=10):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, resp.getheaders(), data


class HttpTest(_ServerCase):
    def test_health(self):
        status, _, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], __import__("app.version", fromlist=["x"]).__version__)
        self.assertFalse(data["stale"])

    def test_favicon(self):
        status, headers, body = self.request("GET", "/favicon.ico")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"<svg"))
        self.assertIn("image/svg+xml", dict(headers)["Content-Type"])

    def test_post_bye_is_accepted(self):
        """关页走的是 sendBeacon（固定 POST）。只处理 GET 的话这里 404，
        进程要等 75 秒心跳过期才退出。"""
        with mock.patch.object(server.WATCHDOG, "bye") as bye:
            status, _, body = self.request("POST", "/api/bye?c=abc123")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        bye.assert_called_once_with("abc123")

    def test_random_charts_without_params(self):
        """缺 dan / n 时用默认值，不能因为默认值是数字就在 .strip() 上炸。"""
        stub = {"ok": True, "items": [], "mode": "rc",
                "used": {"danMin": 5.0, "danMax": 7.0}}
        with mock.patch.object(server.finder, "pick", return_value=stub) as pick:
            status, _, body = self.request("GET", "/api/random-charts")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["ok"])
            pick.assert_called_with("rc", 6.0, "", 8, [])

            status, _, _ = self.request("GET", "/api/random-charts?mode=ln&dan=9&cat=ln&n=4")
            self.assertEqual(status, 200)
            pick.assert_called_with("ln", 9.0, "ln", 4, [])

    def test_bad_content_length_does_not_500(self):
        """非数字的 Content-Length 以前会抛 ValueError，变成 500 + 一份崩溃报告。"""
        status, _, body = self.request("POST", "/api/echo", body=None,
                                       headers={"Content-Length": "abc"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_audio_fetch_status_reports_progress(self):
        """页面靠这个只读接口画出"下到 3.2 / 12.4 MB"，不能连下载锁一起等。"""
        sid = server.SESSIONS.create({}, "", "", beatmap_md5="a" * 32)
        stub = {"stage": "正在从 sayobot 下载", "done": 32768, "total": 1048576,
                "finished": False, "attempt": 1}
        with mock.patch.object(server.audio_fetch, "progress", return_value=stub) as prog:
            status, _, body = self.request("GET", "/api/audio-fetch/status?session=%s" % sid)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["progress"]["stage"], "正在从 sayobot 下载")
        prog.assert_called_once_with("a" * 32)

    def test_status_answers_while_fetch_is_running(self):
        """补音频的 POST 还在跑时，进度接口必须照样回话。

        两个接口在同一个 Handler 上。进度接口一旦去抢下载锁、或者跟着写同一个响应，
        轮询就会一起卡住——界面还是那副"转圈没动静"的样子，等于没做。
        这里用一个故意很慢的 fetch_audio 占住 POST，再量进度接口的响应时间。
        """
        sid = server.SESSIONS.create({}, "", "", beatmap_md5="b" * 32)

        def slow_fetch(*a, **kw):
            time.sleep(1.5)
            return {"ok": False, "error": "假的失败"}

        result = {}
        with mock.patch.object(server.audio_fetch, "fetch_audio", slow_fetch):
            worker = threading.Thread(
                target=lambda: result.update(
                    r=self.request("POST", "/api/audio-fetch",
                                   body=json.dumps({"session": sid}).encode())))
            worker.start()
            time.sleep(0.3)
            t0 = time.time()
            status, _, body = self.request("GET", "/api/audio-fetch/status?session=%s" % sid)
            elapsed = time.time() - t0
            worker.join(15)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertLess(elapsed, 1.0, "进度接口被下载请求挡住了（%.2fs）" % elapsed)
        self.assertEqual(result["r"][0], 200)

    def test_mirror_test_endpoint(self):
        stub = [{"name": "sayobot", "ms": 120, "ok": True, "status": 200, "error": ""},
                {"name": "nerinyan", "ms": 0, "ok": False, "status": 0, "error": "超时"}]
        with mock.patch.object(server.audio_fetch, "test_mirrors", return_value=stub):
            status, _, body = self.request("POST", "/api/mirror-test", body=b"{}")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual([r["name"] for r in data["results"]], ["sayobot", "nerinyan"])
        self.assertEqual(data["results"][0]["ms"], 120)

    def test_audio_fetch_status_unknown_session(self):
        status, _, body = self.request("GET", "/api/audio-fetch/status?session=nope")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["ok"])

    def test_static_file(self):
        status, headers, body = self.request("GET", "/static/js/api.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", dict(headers)["Content-Type"])
        self.assertIn(b"window.API", body)

    def test_path_traversal_is_rejected(self):
        status, _, _ = self.request("GET", "/static/../server.py")
        self.assertEqual(status, 403)

    def test_missing_static(self):
        status, _, _ = self.request("GET", "/static/js/nope.js")
        self.assertEqual(status, 404)

    def test_unknown_route(self):
        status, _, body = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(body)["ok"])

    def test_echo(self):
        status, _, body = self.request("POST", "/api/echo", body=b"hello")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["received"], 5)

    def test_analyze_with_bad_json(self):
        status, _, body = self.request("POST", "/api/analyze", body=b"{oops")
        self.assertEqual(status, 400)
        self.assertFalse(json.loads(body)["ok"])

    def test_analyze_with_bad_base64(self):
        payload = json.dumps({"replay": "!!!"}).encode()
        status, _, body = self.request("POST", "/api/analyze", body=payload)
        self.assertEqual(status, 400)
        self.assertIn("base64", json.loads(body)["error"])

    def test_analyze_with_empty_base64(self):
        payload = json.dumps({"replay": ""}).encode()
        status, _, body = self.request("POST", "/api/analyze", body=payload)
        self.assertEqual(status, 400)
        self.assertIn("没有收到回放", json.loads(body)["error"])

    def test_body_too_large(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/analyze")
        conn.putheader("Content-Length", str(server.MAX_BODY_BYTES + 1))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        resp.read()
        conn.close()

    def _session_with_media(self, data=b"0123456789"):
        d = tempfile.mkdtemp(prefix="score_media_")
        path = os.path.join(d, "a.mp3")
        with open(path, "wb") as f:
            f.write(data)
        sid = server.SESSIONS.create({}, path, path)
        return sid

    # ---- 4K 锁定：三条与"选谱面"有关的入口都要挡住 ----
    def test_beatmap_meta_rejects_non_4k(self):
        import base64

        from tests.helpers import osu_text

        text = osu_text([(1000 + i * 100, i % 7, None) for i in range(30)], keys=7)
        payload = json.dumps({"beatmap": base64.b64encode(text.encode()).decode()}).encode()
        status, _, body = self.request("POST", "/api/beatmap-meta", body=payload)
        self.assertEqual(status, 400)
        err = json.loads(body)["error"]
        self.assertIn("4K", err)
        self.assertIn("7K", err)

    def test_beatmap_meta_accepts_4k(self):
        import base64

        from tests.helpers import osu_text

        text = osu_text([(1000, 0, None)], keys=4)
        payload = json.dumps({"beatmap": base64.b64encode(text.encode()).decode()}).encode()
        status, _, body = self.request("POST", "/api/beatmap-meta", body=payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["keys"], 4)

    def test_analyze_rejects_non_4k_beatmap(self):
        import base64

        from tests.helpers import osr_bytes, osu_text

        bm_text = osu_text([(1000 + i * 120, i % 7, None) for i in range(30)], keys=7)
        replay = osr_bytes([(1000 + i * 120, 1 << (i % 7)) for i in range(30)])
        payload = json.dumps({
            "replay": base64.b64encode(replay).decode(),
            "beatmap": base64.b64encode(bm_text.encode()).decode(),
        }).encode()
        status, _, body = self.request("POST", "/api/analyze", body=payload)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertFalse(data["ok"])
        self.assertIn("4K", data["error"])
        self.assertNotIn("session", data)

    def test_beatmap_search_hides_non_4k(self):
        import unittest.mock as mock

        from app.core.library import Library, LibraryEntry
        from tests.helpers import osu_text, write

        four = write(osu_text([(1000, 0, None)], keys=4, title="FourK"), ".osu")
        seven = write(osu_text([(1000, 0, None)], keys=7, title="SevenK"), ".osu")
        lib = Library()
        lib.entries = [
            LibraryEntry(path=p, md5_raw="0" * 32, md5_lf="0" * 32, md5_crlf="0" * 32,
                         size=1, mtime=0.0)
            for p in (four, seven)
        ]
        with mock.patch.object(server, "get_library", lambda root=None, force=False: lib):
            status, _, body = self.request("POST", "/api/beatmap-search",
                                           body=json.dumps({"query": ""}).encode())
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["count"], 1)
        self.assertEqual([i["keys"] for i in data["items"]], [4])
        self.assertEqual(data["hidden"], 1)

    def test_media_full(self):
        sid = self._session_with_media()
        status, headers, body = self.request("GET", "/api/media/%s/audio" % sid)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"0123456789")
        self.assertEqual(dict(headers)["Accept-Ranges"], "bytes")

    def test_media_range_prefix(self):
        sid = self._session_with_media()
        status, headers, body = self.request("GET", "/api/media/%s/audio" % sid,
                                             headers={"Range": "bytes=0-3"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"0123")
        self.assertEqual(dict(headers)["Content-Range"], "bytes 0-3/10")

    def test_media_range_suffix(self):
        sid = self._session_with_media()
        status, _, body = self.request("GET", "/api/media/%s/audio" % sid,
                                      headers={"Range": "bytes=-4"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"6789")

    def test_media_range_open_ended(self):
        sid = self._session_with_media()
        status, headers, body = self.request("GET", "/api/media/%s/audio" % sid,
                                             headers={"Range": "bytes=7-"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"789")
        self.assertEqual(dict(headers)["Content-Range"], "bytes 7-9/10")

    def test_media_range_out_of_bounds(self):
        sid = self._session_with_media()
        status, headers, _ = self.request("GET", "/api/media/%s/audio" % sid,
                                          headers={"Range": "bytes=99-200"})
        self.assertEqual(status, 416)
        self.assertEqual(dict(headers)["Content-Range"], "bytes */10")

    def test_index_has_asset_version_substituted(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"__ASSET_V__", body)

    def test_alive_and_bye_endpoints(self):
        """页面心跳与关页通知都是 204，不产生任何响应体。"""
        status, _, body = self.request("GET", "/api/alive?c=unit-test")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        status, _, body = self.request("GET", "/api/bye?c=unit-test")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")

    def test_about_panel_has_repo_and_sources(self):
        """「关于」要有项目地址与参考源 —— 用户靠它找更新，删了就是断了一条路。"""
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8", "replace")
        self.assertIn('id="panel-about"', html)
        self.assertIn('data-tab="about"', html)
        self.assertIn("https://github.com/SWt0619/osumania4k_replay_analyser", html)
        self.assertIn("releases/latest", html)
        for src in ("github.com/ppy/osu", "etternagame/etterna", "sayobot.cn",
                    "osumania_map_analyser"):
            self.assertIn(src, html)



    def test_analyze_response_has_no_infinity(self):
        import base64

        from tests.helpers import osr_bytes, osu_text

        bm_text = osu_text([(1000 + i * 125, i % 4, None) for i in range(80)])
        replay = osr_bytes([(1000 + i * 125, 1 << (i % 4)) for i in range(80)])
        payload = json.dumps({
            "replay": base64.b64encode(replay).decode(),
            "beatmap": base64.b64encode(bm_text.encode()).decode(),
        }).encode()
        status, _, body = self.request("POST", "/api/analyze", body=payload)
        self.assertEqual(status, 200)
        self.assertNotIn(b"Infinity", body)
        self.assertNotIn(b"NaN", body)

    def test_full_analyze_then_fetch_beatmap_text(self):
        import base64

        from tests.helpers import osr_bytes, osu_text

        bm_text = osu_text([(1000 + i * 125, i % 4, None) for i in range(120)])
        replay = osr_bytes([(1000 + i * 125, 1 << (i % 4)) for i in range(120)])
        payload = json.dumps({
            "replay": base64.b64encode(replay).decode(),
            "beatmap": base64.b64encode(bm_text.encode()).decode(),
        }).encode()
        status, _, body = self.request("POST", "/api/analyze", body=payload)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        sid = data["session"]
        self.assertTrue(sid)
        self.assertEqual(len(data["notes"]), 120)
        self.assertFalse(data["media"]["audio"])       # 合成谱面没有音频
        # 会话已建立：媒体路由能取到谱面原文，媒体本身按 404 处理
        status, _, body = self.request("GET", "/api/beatmap-text?session=%s" % sid)
        self.assertEqual(status, 200)
        self.assertIn("[HitObjects]", json.loads(body)["text"])
        status, _, _ = self.request("GET", "/api/media/%s/audio" % sid)
        self.assertEqual(status, 404)

    def test_media_unknown_session(self):
        status, _, _ = self.request("GET", "/api/media/nope/audio")
        self.assertEqual(status, 404)

    def test_media_unknown_kind(self):
        sid = self._session_with_media()
        status, _, _ = self.request("GET", "/api/media/%s/whatever" % sid)
        self.assertEqual(status, 404)

    def test_media_bad_note_index(self):
        sid = server.SESSIONS.create({}, "", "")
        status, _, _ = self.request("GET", "/api/media/%s/noteX" % sid)
        self.assertEqual(status, 404)

    def test_beatmap_text_requires_session(self):
        status, _, body = self.request("GET", "/api/beatmap-text?session=nope")
        self.assertEqual(status, 404)
        self.assertIn("会话已过期", json.loads(body)["error"])

    def test_beatmap_text_returns_source(self):
        from tests.helpers import osu_text, write

        path = write(osu_text([(1000, 0, None)]), ".osu")
        sid = server.SESSIONS.create({}, "", "", beatmap_path=path)
        status, _, body = self.request("GET", "/api/beatmap-text?session=%s" % sid)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertIn("[HitObjects]", data["text"])

    def test_beatmap_text_too_large(self):
        d = tempfile.mkdtemp(prefix="score_big_")
        path = os.path.join(d, "big.osu")
        with open(path, "w", encoding="utf-8") as f:
            f.write("x" * (4 * 1024 * 1024 + 10))
        sid = server.SESSIONS.create({}, "", "", beatmap_path=path)
        status, _, _ = self.request("GET", "/api/beatmap-text?session=%s" % sid)
        self.assertEqual(status, 413)

    # ---- 相似谱面：段位由前端算好传回来，后端只负责查索引 ----
    def _recommend(self, sid, dan):
        body = json.dumps({"session": sid, "dan": dan}).encode()
        status, _, raw = self.request("POST", "/api/recommend", body=body)
        return status, raw

    def _session_from_index_row(self):
        from app.core import recommend

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "data", "similar_index.json")
        if not os.path.isfile(path):
            self.skipTest("没有 similar_index.json")
        with open(path, encoding="utf-8") as f:
            rows = json.load(f).get("rows") or []
        if not rows:
            self.skipTest("索引是空的")
        row = rows[0]
        # 曲名留空：这样查询用的那张图本身也在候选里，第一项应当是它自己
        payload = {
            "beatmap": {"notes": 1000, "holds": 0, "artist": "", "title": ""},
            "patternShare": [{"key": c, "share": float(row[12 + i]) * 100}
                             for i, c in enumerate(recommend.CATS)],
        }
        return server.SESSIONS.create(payload, "", ""), row

    def test_recommend_returns_five_items(self):
        sid, row = self._session_from_index_row()
        status, raw = self._recommend(sid, row[5])
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["items"]), 5)
        first = data["items"][0]
        self.assertEqual(first["bid"], row[0])      # 和自己最像
        self.assertEqual(first["danGap"], 0)
        for key in ("bid", "sid", "dan", "danGap", "similarity", "downloadUrl",
                    "pageUrl", "label", "relaxed"):
            self.assertIn(key, first)
        self.assertNotIn(b"Infinity", raw)
        self.assertNotIn(b"NaN", raw)

    def test_recommend_unknown_session(self):
        status, raw = self._recommend("nope", "Reform 5 mid")
        self.assertEqual(status, 404)
        self.assertIn("会话已过期", json.loads(raw)["error"])

    def test_recommend_unknown_dan_returns_empty(self):
        sid, _row = self._session_from_index_row()
        status, raw = self._recommend(sid, "Unknown difficulty")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["items"], [])

    # ---- 跨站防护：只放行本机来源 ----
    def test_options_preflight_from_local_page(self):
        status, headers, _ = self.request(
            "OPTIONS", "/api/analyze",
            headers={"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(status, 204)
        # 回显本机 Origin，而不是 "*"（"*" 等于允许任意网站读本机数据）
        self.assertEqual(dict(headers)["Access-Control-Allow-Origin"],
                         "http://127.0.0.1:%d" % self.port)

    def test_options_without_origin_is_allowed(self):
        status, headers, _ = self.request("OPTIONS", "/api/analyze")
        self.assertEqual(status, 204)
        self.assertNotIn("Access-Control-Allow-Origin", dict(headers))

    def test_foreign_origin_is_rejected(self):
        for method, path, body in (
            ("GET", "/api/paths", None),
            ("POST", "/api/beatmap-search", json.dumps({"query": ""}).encode()),
            ("OPTIONS", "/api/analyze", None),
        ):
            status, headers, raw = self.request(
                method, path, body=body, headers={"Origin": "http://evil.example"})
            self.assertEqual(status, 403, (method, path, raw[:120]))
            self.assertNotIn("Access-Control-Allow-Origin", dict(headers))

    def test_foreign_host_is_rejected(self):
        # DNS rebinding 会把任意域名解析到 127.0.0.1，所以 Host 也要校验
        status, _, raw = self.request("GET", "/api/paths",
                                      headers={"Host": "evil.example:%d" % self.port})
        self.assertEqual(status, 403)
        self.assertIn("Host", json.loads(raw)["error"])

    def test_responses_do_not_advertise_wildcard_cors(self):
        status, headers, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", dict(headers))

    def test_paths_example_hides_windows_username(self):
        """设置页的「例如 …」会被截图发出去，示例里不能带本机账号名。"""
        status, _, raw = self.request("GET", "/api/paths")
        self.assertEqual(status, 200)
        examples = json.loads(raw)["examples"]
        home = os.path.expanduser("~")
        user = os.path.basename(home)
        for key, value in examples.items():
            self.assertNotIn(home, value, key)
            self.assertNotIn(user, value, key)
        self.assertIn("你的用户名", examples["lazer"])

    # ---- 入参类型：非字符串不能打出 500 ----
    def test_bad_field_types_do_not_500(self):
        cases = [
            ("/api/beatmap-search", {"query": ["a"]}),
            ("/api/beatmap-search", {"query": 5, "songsRoot": {"x": 1}}),
            ("/api/paths", {"stableDir": 5, "lazerDir": []}),
            ("/api/recommend", {"session": 1, "dan": ["Gamma"]}),
            ("/api/audio-fetch", {"session": 1}),
            ("/api/analyze-local", {"name": 5}),
            ("/api/analyze-chunked", {"sid": 5}),
        ]
        for path, payload in cases:
            status, _, body = self.request("POST", path, body=json.dumps(payload).encode())
            self.assertLess(status, 500, (path, payload, body[:160]))
            self.assertNotIn(b"AttributeError", body, (path, payload))

    def test_internal_error_still_answers_when_stderr_is_none(self):
        """exe（--noconsole）里 sys.stderr 是 None：500 也必须回得出响应。

        以前异常分支里的 sys.stderr.write 会再抛一次 AttributeError，
        客户端收到的是"连接被直接关掉"，一个字节都没有。
        """
        import io
        real_err = sys.stderr
        sys.stderr = None
        try:
            status, _, body = self.request(
                "POST", "/api/paths", body=json.dumps({"stableDir": 5}).encode())
        finally:
            sys.stderr = real_err
        self.assertLess(status, 500)


class ChartOnlyTest(_ServerCase):
    """只导入 .osu：不算成绩，但要能拿到难度与键型。"""

    def _chart(self, text):
        body = json.dumps({"osu": base64.b64encode(text.encode("utf-8")).decode()}).encode()
        return self.request("POST", "/api/chart", body, {"Content-Type": "application/json"})

    def test_returns_difficulty_and_patterns(self):
        from tests.helpers import osu_text

        objects = [(1000 + i * 120, i % 4, None) for i in range(400)]
        status, _headers, data = self._chart(osu_text(objects, keys=4))
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertTrue(payload["chartOnly"])
        self.assertEqual(payload["beatmap"]["keys"], 4)
        self.assertEqual(payload["beatmap"]["notes"], 400)
        self.assertIn("msd", payload)
        self.assertTrue(payload["patternShare"])
        self.assertIn("mapClass", payload)
        # 前端要拿原文跑和回放页同一套估算链（Sunny → Azusa → Roxy）
        self.assertIn("[HitObjects]", payload["osuText"])
        self.assertGreater(len(payload["osuText"]), 100)

    def test_rejects_non_4k(self):
        from tests.helpers import osu_text

        status, _headers, data = self._chart(osu_text([(1000, 0, None)], keys=7))
        self.assertEqual(status, 400)
        self.assertIn("4K", json.loads(data)["error"])


class LibraryRefreshTest(unittest.TestCase):
    """曲库新鲜度：新下载的谱面不用重启服务就能被找到。

    四条分析入口（上传 / 分片 / 本地目录 / 快捷导入）都汇到 _analyze_and_store，
    刷新挂在它开头；这里守住"别只加在某一条入口上"——快捷导入就漏过一次。
    """

    def test_refresh_uses_ensure_fresh(self):
        lib = mock.Mock()
        lib.ensure_fresh.return_value = True
        lib.entries = [1, 2]
        with mock.patch.object(server, "default_songs_roots", return_value=["/tmp/songs"]), \
                mock.patch.object(server, "get_library", return_value=lib):
            server._refresh_library()
        lib.ensure_fresh.assert_called_once()

    def test_refresh_failure_does_not_raise(self):
        with mock.patch.object(server, "default_songs_roots", return_value=["/tmp/songs"]), \
                mock.patch.object(server, "get_library", side_effect=OSError("boom")):
            server._refresh_library()      # 刷新失败不能挡住分析

    def test_analysis_entry_refreshes_before_parsing(self):
        calls = []
        with mock.patch.object(server, "_refresh_library", side_effect=lambda: calls.append(1)), \
                mock.patch.object(server, "analyze", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                server._analyze_and_store("/tmp/x.osr", None, None)
        self.assertEqual(calls, [1], "分析一开始就该刷新曲库")


class CheckUpdateTest(_ServerCase):
    def test_newer_release_is_reported(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(
            {"tag_name": "v9.9.9", "html_url": "https://example.com", "body": "notes"}
        ).encode()
        with mock.patch("app.server.urllib.request.urlopen", return_value=fake):
            status, _headers, data = self.request("GET", "/api/check-update")
        payload = json.loads(data)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["hasUpdate"])
        self.assertEqual(payload["latest"], "9.9.9")

    def test_network_failure_does_not_500(self):
        with mock.patch("app.server.urllib.request.urlopen", side_effect=OSError("no net")):
            status, _headers, data = self.request("GET", "/api/check-update")
        payload = json.loads(data)
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertIn("no net", payload["error"])


class HardeningTest(unittest.TestCase):
    """启动期与路由之外的防护：单实例检测、崩溃报告、帧解析、窗口上界。"""

    def test_watchdog_expires_after_bye(self):
        """页面关掉（bye）后要能自己退出；没收到过心跳时不能误退。"""
        import time as _t

        dog = server.Watchdog()
        dog.BEAT_TTL = 0.3
        dog.BYE_GRACE = 0.05
        self.assertFalse(dog.any_alive())      # 没有页面 → 但 armed 为假，不会退
        self.assertFalse(dog.armed)

        dog.beat("a")
        self.assertTrue(dog.armed)
        self.assertTrue(dog.any_alive())

        dog.bye("a")
        _t.sleep(0.1)
        self.assertFalse(dog.any_alive())      # 宽限期过后就没了

        dog.beat("b")
        _t.sleep(0.4)                           # 心跳过期
        self.assertFalse(dog.any_alive())

    def test_probe_port_detects_our_server(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertTrue(server._probe_port(port))
            self.assertFalse(server._probe_port(0))
            self.assertFalse(server._probe_port(port + 1) if port < 65535 else False)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_probe_port_rejects_other_services(self):
        import socketserver

        class Other(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(1024)
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")

        httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Other)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertFalse(server._probe_port(port))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_crashreport_writes_standard_sections(self):
        from app.core import crashreport

        def boom():
            raise ValueError("故意炸一个")

        tmp = tempfile.mkdtemp(prefix="score_crash_")
        try:
            with mock.patch.object(server.paths, "DATA_ROOT", tmp):
                try:
                    boom()
                except ValueError as e:
                    path = crashreport.write("单元测试事件", e, context={"请求": "POST /x"})
                self.assertTrue(path and os.path.isfile(path))
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                for needle in ("崩溃报告", "单元测试事件", "Traceback", "ValueError",
                               "POST /x", "server.log", __version__):
                    self.assertIn(needle, text)
                # 同一处堆栈只落一份（用户反复触发不该刷出几百个文件）
                try:
                    boom()
                except ValueError as e:
                    self.assertIsNone(crashreport.write("单元测试事件", e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_crashreport_survives_unwritable_dir(self):
        from app.core import crashreport

        bad = os.path.join(tempfile.gettempdir(), "bad\0dir")
        with mock.patch.object(server.paths, "DATA_ROOT", bad):
            self.assertIsNone(crashreport.write("写不进去", ValueError("x")))

    def test_frame_with_huge_number_is_dropped(self):
        from app.core.osr import _parse_frames

        text = "1|" + "9" * 100000 + "|128|1,100|0|128|1,"
        frames = _parse_frames(text)          # 以前这里抛 OverflowError
        self.assertEqual(len(frames), 1)      # 只留下第二个正常帧
        self.assertEqual(frames[0].mask, 0)

    def test_degenerate_chart_does_not_take_minutes(self):
        """所有物件挤在同一时刻的退化谱面：窗口要抽样，不能 O(n²)。"""
        import time

        from tests.helpers import osr_bytes, osu_text, write

        objects = [(1000, i % 4, None) for i in range(8000)]
        bm = write(osu_text(objects, keys=4), ".osu")
        rep = write(osr_bytes([(1000, 1 << (i % 4)) for i in range(8)]), ".osr")
        t0 = time.perf_counter()
        from app.core.analyze import analyze, set_msd_cache_path

        set_msd_cache_path("")
        analyze(rep, beatmap_path=bm)
        self.assertLess(time.perf_counter() - t0, 20.0)

    def test_cache_dir_falls_back_when_readonly(self):
        """程序目录不可写时缓存要退到 %TEMP%，而不是 import 就把进程带崩。"""
        from app import paths

        real = paths._writable
        paths._writable = lambda p: "osumania_replay_analyser" in p
        try:
            chosen, fallback = paths._pick_cache_dir()
        finally:
            paths._writable = real
        self.assertTrue(fallback)
        self.assertIn("osumania_replay_analyser", chosen)

    def test_writable_rejects_missing_parent(self):
        from app import paths

        self.assertFalse(paths._writable(os.path.join(tempfile.gettempdir(), "a\0b")))

    def test_lazer_storage_fullpath_is_recognised(self):
        from app.core import osu_dirs

        tmp = tempfile.mkdtemp(prefix="score_lazer_")
        data_dir = os.path.join(tmp, "osu-data")
        os.makedirs(os.path.join(tmp, "osu"))
        with open(os.path.join(tmp, "osu", "storage.ini"), "w", encoding="utf-8") as f:
            f.write("[Windows]\nFullPath = %s\n" % data_dir)
        with mock.patch.object(osu_dirs, "_appdata", return_value=tmp):
            got = osu_dirs._lazer_custom_data_dir()
        self.assertIn(os.path.join(data_dir, "Songs"), got)
        shutil.rmtree(tmp, ignore_errors=True)



class ChunkFlowTest(_ServerCase):
    """真实走一遍分片上传：缺片要报错，齐了才拼。"""

    def _upload(self, sid, data, indices):
        for i in indices:
            part = data[i * 64:(i + 1) * 64]
            status, _, body = self.request(
                "POST", "/api/upload-chunk?sid=%s&i=%d" % (sid, i), body=part)
            self.assertEqual(status, 200, body)

    def _data(self):
        from tests.helpers import osr_bytes

        return osr_bytes([(1000 + i * 120, 1 << (i % 4)) for i in range(40)])

    def test_gap_is_rejected(self):
        data = self._data()
        self._upload("gapcase", data, [0, 2])
        payload = json.dumps({"sid": "gapcase"}).encode()
        status, _, body = self.request("POST", "/api/analyze-chunked", body=payload)
        self.assertEqual(status, 400)
        self.assertIn("分片不连续", json.loads(body)["error"])

    def test_complete_upload_reaches_analysis(self):
        data = self._data()
        n = (len(data) + 63) // 64
        self._upload("fullcase", data, range(n))
        payload = json.dumps({"sid": "fullcase"}).encode()
        status, _, body = self.request("POST", "/api/analyze-chunked", body=payload)
        self.assertEqual(status, 200)
        result = json.loads(body)
        # 曲库被替换成空的：分析入口给出"请手动选谱面"，而不是崩在别处
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needsInput"))

    def test_bad_chunk_index(self):
        status, _, _ = self.request("POST", "/api/upload-chunk?sid=x&i=abc", body=b"data")
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
