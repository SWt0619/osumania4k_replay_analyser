"""在线补音频：镜像验收、失败记账、缓存复用（用本地假镜像，不连外网）。"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import audio_fetch  # noqa: E402
from tests.helpers import osu_text, write  # noqa: E402


def make_osz(osu_bytes: bytes, audio_name="audio.mp3", audio_body=b"ID3FAKEAUDIO") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("map.osu", osu_bytes)
        z.writestr(audio_name, audio_body)
    return buf.getvalue()


class FakeMirror:
    def __init__(self, payload: bytes, status: int = 200):
        self.payload = payload
        self.status = status
        self.hits = 0

        mirror = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                mirror.hits += 1
                if mirror.status != 200:
                    self.send_response(mirror.status)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(mirror.payload)))
                self.end_headers()
                self.wfile.write(mirror.payload)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self):
        return "http://127.0.0.1:%d/{sid}" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ChunkedMirror:
    """把响应分几次写出去，慢到足以在下载中途读到进度。"""

    def __init__(self, payload: bytes, parts: int = 4, delay: float = 0.25):
        self.payload = payload
        self.hits = 0
        self._delay = delay
        self._parts = parts
        mirror = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                mirror.hits += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(mirror.payload)))
                self.end_headers()
                step = max(1, len(mirror.payload) // mirror._parts)
                for i in range(0, len(mirror.payload), step):
                    self.wfile.write(mirror.payload[i:i + step])
                    self.wfile.flush()
                    time.sleep(mirror._delay)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self):
        return "http://127.0.0.1:%d/{sid}" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class PickAudioTest(unittest.TestCase):
    def test_exact_name_wins(self):
        names = ["bg.jpg", "other.mp3", "audio.mp3"]
        self.assertEqual(audio_fetch._pick_audio(names, "audio.mp3"), "audio.mp3")

    def test_same_stem_other_extension(self):
        self.assertEqual(audio_fetch._pick_audio(["audio.ogg"], "audio.mp3"), "audio.ogg")

    def test_falls_back_to_any_audio(self):
        self.assertEqual(audio_fetch._pick_audio(["a.txt", "b.flac"], "missing.mp3"), "b.flac")

    def test_none_found(self):
        self.assertEqual(audio_fetch._pick_audio(["a.txt"], "audio.mp3"), "")


class ExtractAndVerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="score_audio_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_extract_writes_audio_with_extension(self):
        osz = os.path.join(self.tmp, "p.osz")
        with open(osz, "wb") as f:
            f.write(make_osz(osu_text([(1000, 0, None)]).encode(), audio_name="song.ogg"))
        out = audio_fetch.extract_audio(osz, "song.mp3", os.path.join(self.tmp, "out"))
        self.assertTrue(out.endswith(".ogg"))
        with open(out, "rb") as f:
            self.assertEqual(f.read(), b"ID3FAKEAUDIO")

    def test_extract_returns_empty_on_bad_zip(self):
        bad = os.path.join(self.tmp, "bad.osz")
        with open(bad, "wb") as f:
            f.write(b"not a zip")
        self.assertEqual(audio_fetch.extract_audio(bad, "a.mp3", os.path.join(self.tmp, "o")), "")

    def test_verify_matches_raw_and_normalized_newlines(self):
        text = osu_text([(1000, 0, None)])
        osz = os.path.join(self.tmp, "v.osz")
        with open(osz, "wb") as f:
            f.write(make_osz(text.encode()))
        raw_md5 = hashlib.md5(text.encode()).hexdigest()
        crlf_md5 = hashlib.md5(text.replace("\n", "\r\n").encode()).hexdigest()
        self.assertTrue(audio_fetch._verify_osz(osz, raw_md5))
        self.assertTrue(audio_fetch._verify_osz(osz, crlf_md5))
        self.assertFalse(audio_fetch._verify_osz(osz, "0" * 32))

    def test_verify_without_md5_accepts(self):
        osz = os.path.join(self.tmp, "n.osz")
        with open(osz, "wb") as f:
            f.write(make_osz(b"osu file format v14\n"))
        self.assertTrue(audio_fetch._verify_osz(osz, ""))


class FetchFlowTest(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="score_cache_")
        self.text = osu_text([(1000, 0, None)])
        self.osu = write(self.text, ".osu")
        with open(self.osu, "rb") as f:
            self.md5 = hashlib.md5(f.read()).hexdigest()
        self.patch = mock.patch.object(audio_fetch, "MIN_INTERVAL", 0.0)
        self.patch.start()
        self.mirrors = mock.patch.object(audio_fetch, "MIRRORS", [])
        self.mirrors.start()

    def tearDown(self):
        self.patch.stop()
        self.mirrors.stop()
        shutil.rmtree(self.cache, ignore_errors=True)

    def test_missing_md5_fails_fast(self):
        res = audio_fetch.fetch_audio(self.osu, "", self.cache)
        self.assertFalse(res["ok"])
        self.assertIn("MD5", res["error"])

    def test_successful_fetch_writes_cache_and_index(self):
        mirror = FakeMirror(make_osz(self.text.encode()))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["source"], "fake")
            self.assertTrue(os.path.isfile(res["path"]))
            # 两次请求：一次 Range 探测（1 字节）、一次真正下载。
            # 大包时探测之后是 8 个分片，小包就直接单连接下完。
            self.assertEqual(mirror.hits, 2)
            # 第二次直接读缓存，不再打镜像
            again = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertTrue(again["cached"])
            self.assertEqual(mirror.hits, 2)
            self.assertEqual(audio_fetch.stats(self.cache)["count"], 1)
        finally:
            mirror.close()

    def test_wrong_beatmap_in_bundle_is_rejected(self):
        mirror = FakeMirror(make_osz(osu_text([(2000, 1, None)]).encode()))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertFalse(res["ok"])
            self.assertIn("没有这张谱面", res["error"])
        finally:
            mirror.close()

    def test_http_error_is_recorded_and_suppressed(self):
        mirror = FakeMirror(b"", status=500)
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            first = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertFalse(first["ok"])
            hits = mirror.hits
            # 失败记账生效：短时间内不再重试
            second = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertFalse(second["ok"])
            self.assertEqual(mirror.hits, hits)
            # force 可以突破记账
            audio_fetch.fetch_audio(self.osu, self.md5, self.cache, force=True)
            self.assertGreater(mirror.hits, hits)
        finally:
            mirror.close()

    def test_beatmap_without_set_id_is_not_fetched(self):
        no_id = osu_text([(1000, 0, None)], set_id=0)
        path = write(no_id, ".osu")
        with open(path, "rb") as f:
            md5 = hashlib.md5(f.read()).hexdigest()
        mirror = FakeMirror(make_osz(no_id.encode()))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(path, md5, self.cache)
            self.assertFalse(res["ok"])
            self.assertIn("图集 id", res["error"])
            self.assertEqual(mirror.hits, 0)
        finally:
            mirror.close()

    def test_config_toggle(self):
        self.assertTrue(audio_fetch.is_enabled(self.cache))
        audio_fetch.set_enabled(self.cache, False)
        self.assertFalse(audio_fetch.is_enabled(self.cache))
        audio_fetch.set_enabled(self.cache, True)
        self.assertTrue(audio_fetch.is_enabled(self.cache))

    def test_cached_audio_rejects_deleted_file(self):
        mirror = FakeMirror(make_osz(self.text.encode()))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            os.remove(res["path"])
            self.assertEqual(audio_fetch.cached_audio(self.cache, self.md5), "")
        finally:
            mirror.close()



def make_osz_multi(entries) -> bytes:
    """entries: [(osu_bytes, audio_name, audio_body)] → .osz 字节。

    同名音频只写一次，模拟真实图包里多个难度共用一首的情形。
    """
    buf = io.BytesIO()
    written = set()
    with zipfile.ZipFile(buf, "w") as z:
        for i, (osu_bytes, audio_name, audio_body) in enumerate(entries):
            z.writestr("map%d.osu" % i, osu_bytes)
            if audio_name not in written:
                z.writestr(audio_name, audio_body)
                written.add(audio_name)
    return buf.getvalue()


class SameSetReuseTest(unittest.TestCase):
    """同一个图包里换难度，不该把整包再下一次。

    一条真实反馈：图包里某个难度缺音频，补一次要下整个包；换个难度再打，
    又要重下一遍。因为缓存原来只按谱面 MD5 记，而同包每个难度 MD5 都不同。
    """

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="score_set_")
        self.tmp = tempfile.mkdtemp(prefix="score_set_fix_")
        self.patch = mock.patch.object(audio_fetch, "MIN_INTERVAL", 0.0)
        self.patch.start()
        self.mirrors = mock.patch.object(audio_fetch, "MIRRORS", [])
        self.mirrors.start()

    def tearDown(self):
        self.patch.stop()
        self.mirrors.stop()
        shutil.rmtree(self.cache, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _osu(self, version, audio="audio.mp3", set_id=900001):
        text = osu_text([(1000, 0, None)], version=version, set_id=set_id)
        return text.replace("AudioFilename: audio.mp3", "AudioFilename: " + audio)

    def _local(self, text):
        path = write(text, ".osu", self.tmp)
        return path, hashlib.md5(text.encode()).hexdigest()

    def _audio_files(self):
        return [f for f in os.listdir(os.path.join(self.cache, "audio"))
                if not f.startswith("_") and not f.endswith(".part")]

    def test_second_difficulty_does_not_refetch_bundle(self):
        easy, hard = self._osu("Easy"), self._osu("Hard")
        path_a, md5_a = self._local(easy)
        path_b, md5_b = self._local(hard)
        body = b"ID3FAKE-shared-song"
        mirror = FakeMirror(make_osz_multi([
            (easy.encode(), "audio.mp3", body),
            (hard.encode(), "audio.mp3", body),
        ]))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            first = audio_fetch.fetch_audio(path_a, md5_a, self.cache)
            self.assertTrue(first["ok"], first)
            hits = mirror.hits

            second = audio_fetch.fetch_audio(path_b, md5_b, self.cache)
            self.assertTrue(second["ok"], second)
            self.assertTrue(second["cached"], "同包另一个难度没命中缓存")
            self.assertEqual(mirror.hits, hits, "又下了一次整包")
            self.assertEqual(second["path"], first["path"])
            # 共用一首时磁盘上只该有一份
            self.assertEqual(len(self._audio_files()), 1)
            self.assertEqual(audio_fetch.stats(self.cache)["count"], 1)
        finally:
            mirror.close()

    def test_different_audio_per_difficulty_kept_separately(self):
        easy = self._osu("Easy", audio="easy.mp3")
        hard = self._osu("Hard", audio="hard.mp3")
        path_a, md5_a = self._local(easy)
        path_b, md5_b = self._local(hard)
        mirror = FakeMirror(make_osz_multi([
            (easy.encode(), "easy.mp3", b"EASY-BODY"),
            (hard.encode(), "hard.mp3", b"HARD-BODY-LONGER"),
        ]))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            first = audio_fetch.fetch_audio(path_a, md5_a, self.cache)
            self.assertTrue(first["ok"], first)
            second = audio_fetch.fetch_audio(path_b, md5_b, self.cache)
            self.assertTrue(second["ok"], second)
            self.assertTrue(second["cached"])
            self.assertNotEqual(first["path"], second["path"])
            with open(first["path"], "rb") as f:
                self.assertEqual(f.read(), b"EASY-BODY")
            with open(second["path"], "rb") as f:
                self.assertEqual(f.read(), b"HARD-BODY-LONGER")
            self.assertEqual(len(self._audio_files()), 2)
            self.assertEqual(audio_fetch.stats(self.cache)["count"], 2)
        finally:
            mirror.close()

    def test_broken_osu_in_bundle_is_skipped(self):
        good = self._osu("Insane")
        path, md5 = self._local(good)
        payload = make_osz_multi([
            (b"osu file format v14\n\n[General]\nAudioFilename: missing.mp3\n", "missing.mp3", b"X"),
            (good.encode(), "audio.mp3", b"GOOD-BODY"),
        ])
        mirror = FakeMirror(payload)
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(path, md5, self.cache)
            self.assertTrue(res["ok"], res)
        finally:
            mirror.close()

    def test_failure_does_not_wipe_sets_table(self):
        """失败记账走的是另一条写索引的路径，不能把已存好的图集表冲掉。"""
        audio_fetch.save_index(self.cache, {"aa": {"file": "x.mp3"}},
                               {"77": {"maps": {"bb": "x.mp3"}}})
        audio_fetch.save_index(self.cache, {"aa": {"file": "x.mp3"}, "cc": {"failed": True}})
        self.assertIn("77", audio_fetch._read_index(self.cache)["sets"])


class ProgressTest(unittest.TestCase):
    """补音频期间要能让界面读到"下到多少、在干什么"。

    这一条对应的真实问题：补一次要下整个谱面包（几十 MB、最长 45 秒），
    期间界面上只有一句不动的"正在尝试补一份…"，用户会当成程序卡死。
    """

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="score_prog_")
        self.text = osu_text([(1000, 0, None)])
        self.osu = write(self.text, ".osu")
        with open(self.osu, "rb") as f:
            self.md5 = hashlib.md5(f.read()).hexdigest()
        audio_fetch._PROGRESS.clear()
        self.patch = mock.patch.object(audio_fetch, "MIN_INTERVAL", 0.0)
        self.patch.start()
        self.mirrors = mock.patch.object(audio_fetch, "MIRRORS", [])
        self.mirrors.start()

    def tearDown(self):
        self.patch.stop()
        self.mirrors.stop()
        audio_fetch._PROGRESS.clear()
        shutil.rmtree(self.cache, ignore_errors=True)

    def test_no_task_returns_empty(self):
        self.assertEqual(audio_fetch.progress(self.md5), {})
        self.assertEqual(audio_fetch.progress(""), {})

    def test_finished_progress_reports_result(self):
        mirror = FakeMirror(make_osz(self.text.encode()))
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertTrue(res["ok"], res)
            p = audio_fetch.progress(self.md5)
            self.assertEqual(p["stage"], "完成")
            self.assertTrue(p["finished"])
            self.assertTrue(p["ok"])
            self.assertEqual(p["mirror"], "fake")
            self.assertGreater(p["done"], 0)
            self.assertEqual(p["total"], p["done"])
            # 给界面看的东西里不该带线程 id
            self.assertNotIn("owner", p)
            self.assertIn("elapsed", p)
        finally:
            mirror.close()

    def test_progress_moves_while_downloading(self):
        payload = make_osz(self.text.encode(), audio_body=b"x" * 300000)
        mirror = ChunkedMirror(payload, parts=4, delay=0.3)
        audio_fetch.MIRRORS = [("slow", mirror.url(), {})]
        result = {}
        worker = threading.Thread(
            target=lambda: result.update(res=audio_fetch.fetch_audio(self.osu, self.md5, self.cache)))
        try:
            worker.start()
            deadline = time.time() + 5
            mid = {}
            while time.time() < deadline:
                p = audio_fetch.progress(self.md5)
                if p and not p.get("finished") and p.get("done"):
                    mid = p
                    break
                time.sleep(0.02)
            worker.join(15)
            self.assertTrue(result.get("res", {}).get("ok"), result)
            self.assertTrue(mid, "下载期间没有读到进度")
            self.assertFalse(mid["finished"])
            self.assertEqual(mid["mirror"], "slow")
            self.assertIn("slow", mid["stage"])
            self.assertGreater(mid["done"], 0)
            self.assertEqual(mid["total"], len(payload))
            self.assertEqual(mid["attempt"], 1)
        finally:
            mirror.close()

    def test_failed_progress_carries_error(self):
        mirror = FakeMirror(b"", status=500)
        audio_fetch.MIRRORS = [("fake", mirror.url(), {})]
        try:
            res = audio_fetch.fetch_audio(self.osu, self.md5, self.cache)
            self.assertFalse(res["ok"])
            p = audio_fetch.progress(self.md5)
            self.assertTrue(p["finished"])
            self.assertFalse(p["ok"])
            self.assertIn("500", p["error"])
        finally:
            mirror.close()


class MirrorLatencyTest(unittest.TestCase):
    """设置页的「测试连接」：走一次真实下载链路，量延迟、报顺序、失败也不抛异常。"""

    def _serve(self, handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return "http://127.0.0.1:%d/{sid}" % port

    def _probe(self, tpl):
        old = audio_fetch.MIRRORS
        audio_fetch.MIRRORS = [("probe", tpl, {})]
        try:
            return audio_fetch.test_mirrors()
        finally:
            audio_fetch.MIRRORS = old

    def test_reports_each_mirror_in_order(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"PK\x03\x04" + b"x" * 64
                self.send_response(206)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/{sid}" % port
        old = audio_fetch.MIRRORS
        audio_fetch.MIRRORS = [("first", url, {}), ("second", url, {})]
        try:
            rows = audio_fetch.test_mirrors()
        finally:
            audio_fetch.MIRRORS = old
            httpd.shutdown()
            httpd.server_close()
        # 结果顺序跟 MIRRORS 一致，不按"谁先回来"排
        self.assertEqual([r["name"] for r in rows], ["first", "second"])
        self.assertTrue(all(r["ok"] for r in rows), rows)
        self.assertTrue(all(r["reachable"] for r in rows), rows)
        self.assertEqual([r["status"] for r in rows], [206, 206])
        self.assertTrue(all(r["ms"] >= 0 for r in rows))

    def test_forbidden_is_not_counted_as_ok(self):
        """403 / 405 这类以前被当成"连通"，界面上显示成正常延迟。实际补音频下不动。"""

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        rows = self._probe(self._serve(H))
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ok"])
        self.assertTrue(rows[0]["reachable"], "连得上，只是被拒绝")
        self.assertEqual(rows[0]["status"], 403)
        self.assertIn("403", rows[0]["error"])

    def test_empty_body_is_not_counted_as_ok(self):
        """回了个 200 却没有数据（空壳），同样不能用。"""

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        rows = self._probe(self._serve(H))
        self.assertFalse(rows[0]["ok"])
        self.assertTrue(rows[0]["reachable"])
        self.assertIn("没有数据", rows[0]["error"])

    def test_dead_mirror_is_reported_not_raised(self):
        """连不上就记失败，不能把异常抛给接口层。

        直接连一个关掉的端口会受系统代理影响（代理可能替它回一个 502，
        那在测速看来就是"连通"），所以这里直接把 urlopen 打成超时。
        """
        from urllib.error import URLError

        old = audio_fetch.MIRRORS
        audio_fetch.MIRRORS = [("dead", "http://127.0.0.1:1/{sid}", {})]
        try:
            with mock.patch.object(audio_fetch, "urlopen", side_effect=URLError("timed out")):
                rows = audio_fetch.test_mirrors()
        finally:
            audio_fetch.MIRRORS = old
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ok"])
        self.assertFalse(rows[0]["reachable"])
        self.assertIn("timed out", rows[0]["error"])

class RangeMirror:
    """支持 Range 的假镜像。mode: "range" 正常分段；"ignore" 无视 Range 直接整包。"""

    def __init__(self, payload: bytes, mode: str = "range", status: int = 0):
        self.payload = payload
        self.mode = mode
        self.status = status
        self.hits = 0
        self.ranges = []
        mirror = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                mirror.hits += 1
                if mirror.status:
                    self.send_response(mirror.status)
                    self.end_headers()
                    return
                header = self.headers.get("Range") or ""
                if header:
                    mirror.ranges.append(header)
                if mirror.mode == "ignore" or not header.startswith("bytes="):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(mirror.payload)))
                    self.end_headers()
                    self.wfile.write(mirror.payload)
                    return
                spec = header[len("bytes="):]
                first, _, last = spec.partition("-")
                a = int(first or 0)
                b = int(last) if last else len(mirror.payload) - 1
                b = min(b, len(mirror.payload) - 1)
                body = mirror.payload[a:b + 1]
                self.send_response(206)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, len(mirror.payload)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self):
        return "http://127.0.0.1:%d/{sid}" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ParallelFetchTest(unittest.TestCase):
    """分段并发取包：拼回来必须逐字节对得上，镜像不支持时退回单连接。"""

    def setUp(self):
        self.patch = mock.patch.object(audio_fetch, "MIN_INTERVAL", 0.0)
        self.patch.start()
        self.small = mock.patch.object(audio_fetch, "PARALLEL_MIN_BYTES", 64)
        self.small.start()
        self.tmp = tempfile.mkdtemp()
        self.sink = os.path.join(self.tmp, "pack.osz")

    def tearDown(self):
        self.patch.stop()
        self.small.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reassembles_exactly(self):
        payload = os.urandom(300 * 1024)
        mirror = RangeMirror(payload)
        try:
            seen = []
            audio_fetch._get(mirror.url().format(sid=1), sink=self.sink,
                             on_bytes=lambda d, t: seen.append((d, t)))
            with open(self.sink, "rb") as f:
                self.assertEqual(f.read(), payload)
        finally:
            mirror.close()
        # 1 次探测 + 若干分片，不该是整包单连接
        self.assertGreater(len(mirror.ranges), 2)
        self.assertTrue(any(r.startswith("bytes=0-0") for r in mirror.ranges))
        # 进度最后一条必须是「下完了」
        self.assertEqual(seen[-1][0], len(payload))
        self.assertEqual(seen[-1][1], len(payload))

    def test_falls_back_when_ranges_ignored(self):
        payload = os.urandom(200 * 1024)
        mirror = RangeMirror(payload, mode="ignore")
        try:
            audio_fetch._get(mirror.url().format(sid=1), sink=self.sink)
            with open(self.sink, "rb") as f:
                self.assertEqual(f.read(), payload)
        finally:
            mirror.close()

    def test_falls_back_on_403(self):
        mirror = RangeMirror(b"x" * 4096, status=403)
        try:
            with self.assertRaises(Exception):
                audio_fetch._get(mirror.url().format(sid=1), sink=self.sink)
        finally:
            mirror.close()

    def test_no_leftover_part_files(self):
        payload = os.urandom(120 * 1024)
        mirror = RangeMirror(payload)
        try:
            audio_fetch._get(mirror.url().format(sid=1), sink=self.sink)
        finally:
            mirror.close()
        leftovers = [n for n in os.listdir(self.tmp) if ".p" in n]
        self.assertEqual(leftovers, [])

    def test_probe_reports_zero_without_range_support(self):
        payload = b"y" * 1024
        mirror = RangeMirror(payload, mode="ignore")
        try:
            total = audio_fetch._probe_total(mirror.url().format(sid=1),
                                             {"User-Agent": "t"})
            self.assertEqual(total, 0)
        finally:
            mirror.close()

    def test_small_payload_uses_single_connection(self):
        """小于阈值就不拆：小包握手比省下的时间还贵。"""
        self.small.stop()
        try:
            payload = os.urandom(1024)
            mirror = RangeMirror(payload)
            try:
                audio_fetch._get(mirror.url().format(sid=1), sink=self.sink)
            finally:
                mirror.close()
            # 只有那一次 1 字节探测，没有分片请求
            self.assertEqual(mirror.ranges, ["bytes=0-0"])
            with open(self.sink, "rb") as f:
                self.assertEqual(f.read(), payload)
        finally:
            self.small.start()


if __name__ == "__main__":
    unittest.main()
