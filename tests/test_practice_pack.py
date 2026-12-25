"""练习切片的打包：.osz 里除了谱面和音频，还要带上背景图。

为什么单独锁这条：游戏里只要谱面 [Events] 那一行还指着 bg.jpg，包里没有这张图，
进图就是一片纯色底。切片本身不该丢这个信息。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import beatmap  # noqa: E402
from tests.helpers import osu_text  # noqa: E402


def tiny_wav(frames: int = 4410) -> bytes:
    rate = 44100
    body = b"\x00" * (frames * 4)
    return (b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVE" + b"fmt "
            + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16)
            + b"data" + struct.pack("<I", len(body)) + body)


class BackgroundNameTest(unittest.TestCase):
    def test_reads_filename_from_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "map.osu")
            with open(path, "w", encoding="utf-8") as f:
                f.write(osu_text([(1000, 0, None), (2000, 1, None)]))
            bm = beatmap.parse_osu_file(path)
            self.assertEqual(bm.background_filename, "bg.jpg")
            self.assertEqual(bm.background_path, "")   # 文件不在，就别给路径

    def test_missing_events_gives_empty(self):
        text = osu_text([(1000, 0, None)])
        text = text.replace('[Events]\n0,0,"bg.jpg",0,0\n', "[Events]\n")
        bm = beatmap.parse_osu_text(text, "map.osu")
        self.assertEqual(bm.background_filename, "")


class PackTest(unittest.TestCase):
    """走一遍 cut → pack，检查 zip 内容。"""

    @classmethod
    def setUpClass(cls):
        import app.server as srv

        cls.srv = srv
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.osu = os.path.join(self.tmp, "map.osu")
        with open(self.osu, "w", encoding="utf-8") as f:
            f.write(osu_text([(1000, 0, None), (2000, 1, None), (3000, 2, None),
                              (4000, 3, None), (5000, 0, 6000)] * 4))
        with open(os.path.join(self.tmp, "audio.mp3"), "wb") as f:
            f.write(b"ID3FAKEAUDIO")
        with open(os.path.join(self.tmp, "bg.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0FAKEJPEG")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _call(self, path, body=None, raw=None):
        data = raw if raw is not None else json.dumps(body or {}).encode()
        headers = {"Content-Type": "application/octet-stream" if raw is not None
                   else "application/json"}
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path),
                                     data=data, method="POST", headers=headers)
        with self.opener.open(req, timeout=10) as r:
            return r.read()

    def _session(self):
        payload = {"summary": {}, "categories": {}, "msd": {"overall": 20.0}}
        return self.srv.SESSIONS.create(payload, "", "", beatmap_path=self.osu)

    def test_pack_includes_background(self):
        sid = self._session()
        cut = json.loads(self._call("/api/practice/cut",
                                    {"session": sid, "t0": 1000, "t1": 6000}))
        self.assertIn('0,0,"bg.jpg"', cut["osuText"])
        raw = self._call(cut["packUrl"], raw=tiny_wav())
        z = zipfile.ZipFile(io.BytesIO(raw))
        names = z.namelist()
        self.assertIn("bg.jpg", names)
        self.assertEqual(z.read("bg.jpg"), b"\xff\xd8\xff\xe0FAKEJPEG")
        self.assertTrue(any(n.endswith(".wav") for n in names))
        self.assertTrue(any(n.endswith(".osu") for n in names))

    def test_pack_without_background_still_works(self):
        os.remove(os.path.join(self.tmp, "bg.jpg"))
        sid = self._session()
        cut = json.loads(self._call("/api/practice/cut",
                                    {"session": sid, "t0": 1000, "t1": 6000}))
        raw = self._call(cut["packUrl"], raw=tiny_wav())
        names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
        self.assertNotIn("bg.jpg", names)
        self.assertTrue(any(n.endswith(".wav") for n in names))


if __name__ == "__main__":
    unittest.main()
