"""谱面包下载：地址白名单、任务进度、产物清理（用本地假镜像，不连外网）。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import audio_fetch, map_download  # noqa: E402
from tests.test_audio_fetch import RangeMirror  # noqa: E402


def wait_done(job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = map_download.status(job_id)
        if info and info["state"] != "running":
            return info
        time.sleep(0.05)
    raise AssertionError("下载没有在 %.0f 秒内结束" % timeout)


class ValidateTest(unittest.TestCase):
    def test_rejects_plain_http(self):
        with self.assertRaises(ValueError):
            map_download.validate("http://dl.sayobot.cn/beatmaps/download/novideo/1")

    def test_rejects_unknown_host(self):
        with self.assertRaises(ValueError):
            map_download.validate("https://example.com/x.osz")

    def test_rejects_empty(self):
        with self.assertRaises(ValueError):
            map_download.validate("")

    def test_accepts_sayobot(self):
        url = "https://dl.sayobot.cn/beatmaps/download/novideo/126132"
        self.assertEqual(map_download.validate(url), url)

    def test_rejects_localhost(self):
        # 这个接口跑在本机上，不设白名单等于给任意网站一个 SSRF 入口
        with self.assertRaises(ValueError):
            map_download.validate("https://127.0.0.1:8806/api/health")


class DownloadFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patch = mock.patch.object(audio_fetch, "MIN_INTERVAL", 0.0)
        self.patch.start()
        self.small = mock.patch.object(audio_fetch, "PARALLEL_MIN_BYTES", 64)
        self.small.start()
        # 假镜像跑在 127.0.0.1 上，测试里放开地址校验
        self.allow = mock.patch.object(map_download, "validate", lambda url: url)
        self.allow.start()

    def tearDown(self):
        self.allow.stop()
        self.small.stop()
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _download(self, payload: bytes, name="Artist - Title.osz") -> tuple[dict, str]:
        mirror = RangeMirror(payload)
        try:
            job = map_download.start(mirror.url().format(sid=1), name, self.tmp)
            info = wait_done(job["id"])
        finally:
            mirror.close()
        path, shown = map_download.path_of(job["id"])
        return {"info": info, "path": path, "name": shown}, job["id"]

    def test_download_reassembles_exactly(self):
        payload = os.urandom(200 * 1024)
        got, _ = self._download(payload)
        self.assertEqual(got["info"]["state"], "done", got["info"])
        self.assertEqual(got["info"]["size"], len(payload))
        with open(got["path"], "rb") as f:
            self.assertEqual(f.read(), payload)
        self.assertTrue(got["name"].endswith(".osz"))

    def test_progress_reaches_total(self):
        payload = os.urandom(150 * 1024)
        got, _ = self._download(payload)
        self.assertEqual(got["info"]["received"], len(payload))
        self.assertEqual(got["info"]["total"], len(payload))

    def test_name_is_sanitized(self):
        payload = b"x" * 1024
        got, _ = self._download(payload, name='a/b:c*?"<>|.osz')
        self.assertNotIn("/", got["name"])
        self.assertNotIn(":", got["name"])

    def test_empty_name_falls_back(self):
        payload = b"x" * 1024
        got, _ = self._download(payload, name="")
        self.assertEqual(got["name"], "beatmap.osz")

    def test_http_error_becomes_error_state(self):
        mirror = RangeMirror(b"", status=404)
        try:
            job = map_download.start(mirror.url().format(sid=1), "x.osz", self.tmp)
            info = wait_done(job["id"])
        finally:
            mirror.close()
        self.assertEqual(info["state"], "error")
        self.assertTrue(info["error"])
        path, _ = map_download.path_of(job["id"])
        self.assertEqual(path, "")

    def test_drop_removes_file(self):
        payload = b"y" * 2048
        got, job_id = self._download(payload)
        self.assertTrue(os.path.isfile(got["path"]))
        map_download.drop(job_id)
        self.assertFalse(os.path.exists(got["path"]))
        self.assertIsNone(map_download.status(job_id))

    def test_status_unknown_job(self):
        self.assertIsNone(map_download.status("nope"))
        self.assertEqual(map_download.path_of("nope"), ("", ""))

    def test_cleanup_drops_old_files(self):
        folder = os.path.join(self.tmp, "downloads")
        os.makedirs(folder, exist_ok=True)
        old = os.path.join(folder, "old.osz")
        with open(old, "wb") as f:
            f.write(b"z")
        past = time.time() - map_download.JOB_TTL - 60
        os.utime(old, (past, past))
        fresh = os.path.join(folder, "fresh.osz")
        with open(fresh, "wb") as f:
            f.write(b"z")
        self.assertGreaterEqual(map_download.cleanup(self.tmp), 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))


class EndpointTest(unittest.TestCase):
    """三个 HTTP 接口的边界：地址不合法 400、任务不存在 404、文件未就绪 404。"""

    @classmethod
    def setUpClass(cls):
        import app.server as srv
        from http.server import ThreadingHTTPServer as Server

        cls.srv = srv
        cls.httpd = Server(("127.0.0.1", 0), srv.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _post(self, path, body):
        import urllib.request
        import urllib.error

        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _get(self, path):
        import urllib.request
        import urllib.error

        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path),
                                        timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_rejects_foreign_host(self):
        code, body = self._post("/api/map/download", {"url": "https://evil.example/x",
                                                      "name": "x"})
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])
        self.assertIn("镜像", body["error"])

    def test_rejects_missing_url(self):
        code, body = self._post("/api/map/download", {})
        self.assertEqual(code, 400)

    def test_status_unknown(self):
        code, body = self._get("/api/map/download/status?id=deadbeef")
        self.assertEqual(code, 404)

    def test_file_before_ready(self):
        code, _ = self._get("/api/map/download/file?id=deadbeef")
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
