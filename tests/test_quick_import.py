"""快捷导入：从导出目录里挑「刚打完那一份」，以及页面取结果的两条接口。

这里不碰真实曲库，也不碰真实的 osu! 目录：目录列表与"最新一份"都靠打桩，
所以测试在任何机器上都能跑。
"""

from __future__ import annotations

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
from app.core import quick_import  # noqa: E402


def _touch(directory: str, name: str, age: float, size: int = 512) -> str:
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


class CandidatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="quick_")
        self.patch = mock.patch.object(quick_import, "replay_dirs", lambda: [self.tmp])
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_newest_first_and_filters(self):
        _touch(self.tmp, "old.osr", age=300)
        _touch(self.tmp, "new.osr", age=5)
        _touch(self.tmp, "empty.osr", age=1, size=0)
        _touch(self.tmp, "notes.txt", age=1)
        rows = quick_import.candidates()
        self.assertEqual([r["name"] for r in rows], ["new.osr", "old.osr"])

    def test_latest_respects_window(self):
        _touch(self.tmp, "recent.osr", age=30)
        self.assertIsNotNone(quick_import.latest(within=600))
        self.assertIsNone(quick_import.latest(within=10))

    def test_latest_none_when_empty(self):
        self.assertIsNone(quick_import.latest())
        self.assertEqual(quick_import.candidates(), [])

    def test_label(self):
        _touch(self.tmp, "Player - Song [Insane].osr", age=1)
        item = quick_import.latest()
        label = quick_import.label(item)
        self.assertIn("Player - Song [Insane]", label)
        self.assertIn("Replays", label)


class _QuickServerCase(unittest.TestCase):
    """只起一个真的 HTTP 服务，验证两条接口通着。"""

    @classmethod
    def setUpClass(cls):
        from app.core.library import Library

        cls.tmp = tempfile.mkdtemp(prefix="quick_http_")
        cls.patches = [
            mock.patch.object(server, "get_library", lambda root=None, force=False: Library()),
            mock.patch.object(server, "CHUNK_DIR", os.path.join(cls.tmp, "chunks")),
        ]
        for p in cls.patches:
            p.start()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        with server.QUICK_LOCK:
            server.QUICK.update(token=0, session="", payload=None, path="", mtime=0.0,
                                error="", busy=False)

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, json.loads(data.decode("utf-8") or "{}")


class QuickApiTest(_QuickServerCase):
    def test_pending_starts_empty(self):
        status, data = self.request("GET", "/api/quick/pending?since=0")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["token"], 0)
        self.assertIsNone(data["data"])
        self.assertEqual(data["error"], "")
        self.assertFalse(data["busy"])

    def test_pending_wakes_up_when_analysis_starts(self):
        """长轮询要能被"开始分析了"叫醒，页面才能立刻显示加载提示。"""
        def mark_busy():
            time.sleep(0.3)
            with server.QUICK_COND:
                server.QUICK["busy"] = True
                server.QUICK_COND.notify_all()

        threading.Thread(target=mark_busy, daemon=True).start()
        t0 = time.perf_counter()
        status, data = self.request("GET", "/api/quick/pending?since=0&wait=5")
        cost = time.perf_counter() - t0
        self.assertEqual(status, 200)
        self.assertTrue(data["busy"])
        self.assertLess(cost, 3.0, "应该被 notify 叫醒，而不是等满 5 秒")

    def test_import_without_replay_explains_what_to_do(self):
        with mock.patch.object(server.quick_import, "latest", return_value=None):
            status, data = self.request("POST", "/api/quick-import", b"{}")
        self.assertEqual(status, 404)
        self.assertIn("F2", data["error"])

    def test_import_publishes_result_for_polling(self):
        item = {"path": "/tmp/a.osr", "name": "a.osr", "mtime": 123.0,
                "dir": "/tmp", "source": "Replays"}
        payload = {"ok": True, "session": "sid-1", "beatmap": {}, "summary": {}}
        with mock.patch.object(server.quick_import, "latest", return_value=item), \
                mock.patch.object(server, "_analyze_and_store", return_value=dict(payload)):
            status, data = self.request("POST", "/api/quick-import", b"{}")
        self.assertEqual(status, 200)
        self.assertEqual(data["token"], 1)
        self.assertEqual(data["session"], "sid-1")

        status, data = self.request("GET", "/api/quick/pending?since=0")
        self.assertEqual(data["token"], 1)
        self.assertEqual(data["data"]["session"], "sid-1")
        # 同一个 token 再问一次就不该再传整个结果
        status, data = self.request("GET", "/api/quick/pending?since=1")
        self.assertIsNone(data["data"])

    def test_same_replay_is_not_analyzed_twice(self):
        item = {"path": "/tmp/a.osr", "name": "a.osr", "mtime": 123.0,
                "dir": "/tmp", "source": "Replays"}
        payload = {"ok": True, "session": "sid-1"}
        calls = []

        def fake_analyze(*_a, **_kw):
            calls.append(1)
            return dict(payload)

        with mock.patch.object(server.quick_import, "latest", return_value=item), \
                mock.patch.object(server, "_analyze_and_store", side_effect=fake_analyze):
            first = self.request("POST", "/api/quick-import", b"{}")
            second = self.request("POST", "/api/quick-import", b"{}")
        self.assertEqual(first[0], 200)
        self.assertEqual(second[0], 200)
        self.assertEqual(len(calls), 1, "同一份回放连按两次不该重新分析")
        # 但要给页面一个"新 token"，否则用户按了看不到任何反应
        self.assertEqual(second[1]["token"], first[1]["token"] + 1)


class HotkeyApiTest(_QuickServerCase):
    """快捷键的读/写。注册本身会碰系统 API，这里全部打桩。"""

    def test_info(self):
        status, data = self.request("GET", "/api/hotkey")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIn("combo", data)
        # 测试进程里没有启动热键线程，所以这里必然是未启用
        self.assertFalse(data["active"])

    def test_rejects_combo_without_modifier(self):
        # 单键会被游戏和其他程序大量占用，必须要求带修饰键
        status, data = self.request("POST", "/api/hotkey", b'{"combo":"F2"}')
        self.assertEqual(status, 400)
        self.assertIn("Ctrl", data["error"])

    def test_rejects_unknown_key(self):
        status, data = self.request("POST", "/api/hotkey", b'{"combo":"Shift+F99"}')
        self.assertEqual(status, 400)

    def test_saves_and_restarts(self):
        tmp = tempfile.mkdtemp(prefix="hotkey_cfg_")
        fake = {"ok": True, "combo": "Ctrl+Alt+F2", "error": ""}
        try:
            with mock.patch.object(server, "CACHE_DIR", tmp), \
                    mock.patch.object(server.hotkey, "stop") as stop, \
                    mock.patch.object(server.hotkey, "start", return_value=(True, "")) as start, \
                    mock.patch.object(server.hotkey, "status", return_value=fake):
                status, data = self.request("POST", "/api/hotkey", b'{"combo":"Ctrl+Alt+F2"}')
            self.assertEqual(status, 200)
            self.assertTrue(data["active"])
            self.assertEqual(data["combo"], "Ctrl+Alt+F2")
            start.assert_called_once()
            stop.assert_called_once()
            with open(os.path.join(tmp, "config.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["quickHotkey"], "Ctrl+Alt+F2")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
