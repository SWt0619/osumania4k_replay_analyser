"""测试素材：合成 .osu 文本与 .osr 二进制。

真实回放不便进仓库，所以这里按官方格式现造：.osu 直接写文本，
.osr 按 `LegacyScoreDecoder` 的字段顺序拼字节，压缩块用 LZMA alone。
"""

from __future__ import annotations

import io
import lzma
import os
import struct
import tempfile

def osu_text(objects, keys=4, od=8.0, title="Test Song", artist="Tester",
             version="Insane", set_id=123456, beatmap_id=None,
             title_unicode=None, artist_unicode=None):
    """objects: [(time_ms, column, end_time_or_None)] → .osu 文本。

    title_unicode / artist_unicode 只在显式给出时与 Title / Artist 不同，
    beatmap_id 只在显式给出时才写 BeatmapID 行（老谱面可能没有这一行）。
    """
    meta = [
        "Title:%s" % title,
        "TitleUnicode:%s" % (title if title_unicode is None else title_unicode),
        "Artist:%s" % artist,
        "ArtistUnicode:%s" % (artist if artist_unicode is None else artist_unicode),
        "Creator:Mapper",
        "Version:%s" % version,
        "BeatmapSetID:%s" % set_id,
    ]
    if beatmap_id is not None:
        meta.insert(0, "BeatmapID:%s" % beatmap_id)
    head = [
        "osu file format v14",
        "",
        "[General]",
        "AudioFilename: audio.mp3",
        "AudioLeadIn: 0",
        "PreviewTime: -1",
        "Mode: 3",
        "",
        "[Metadata]",
    ] + meta + [
        "",
        "[Difficulty]",
        "HPDrainRate:8",
        "CircleSize:%s" % keys,
        "OverallDifficulty:%s" % od,
        "ApproachRate:5",
        "SliderMultiplier:1.4",
        "SliderTickRate:1",
        "",
        "[Events]",
        '0,0,"bg.jpg",0,0',
        "",
        "[TimingPoints]",
        "0,500,4,2,1,60,1,0",
        "1000,-100,4,2,1,60,0,0",
        "",
        "[HitObjects]",
    ]
    body = []
    for t, col, end in objects:
        x = int((col + 0.5) * 512 / keys)
        if end is None:
            body.append("%d,192,%d,1,0,0:0:0:0:" % (x, t))
        else:
            body.append("%d,192,%d,128,0,%d:0:0:0:0:" % (x, t, end))
    return "\n".join(head + body) + "\n"


def _osu_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    out = bytearray([0x0B])
    n = len(raw)
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out) + raw


def osr_bytes(frames, beatmap_md5="0" * 32, player="tester", score=900000, max_combo=100,
              mods=0, counts=(100, 5, 1, 0, 0, 2), version=20140721, perfect=1,
              ticks=0, truncated=False, online_id=None, score_info=None):
    """frames: [(绝对时间 ms, 位掩码)] → 完整 .osr 字节。"""
    lines = ["-12345|0|0|0"]
    prev = 0.0
    for t, mask in frames:
        lines.append("%s|%d|0|0" % (round(t - prev), mask))
        prev = t
    packed = lzma.compress((",".join(lines) + ",").encode("utf-8"), format=lzma.FORMAT_ALONE)

    buf = io.BytesIO()
    buf.write(bytes([3]))                       # mode = mania
    buf.write(struct.pack("<i", version))
    buf.write(_osu_string(beatmap_md5))
    buf.write(_osu_string(player))
    buf.write(_osu_string("replaymd5replaymd5replaymd5replaymd5"))
    for c in counts:
        buf.write(struct.pack("<H", c))
    buf.write(struct.pack("<i", score))
    buf.write(struct.pack("<H", max_combo))
    buf.write(bytes([perfect]))
    buf.write(struct.pack("<i", mods))
    buf.write(_osu_string(""))
    buf.write(struct.pack("<q", ticks))
    # 声明的长度比实际字节多 = 文件被截断
    buf.write(struct.pack("<i", len(packed) + (64 if truncated else 0)))
    buf.write(packed)
    if online_id is not None:
        buf.write(struct.pack("<q", online_id))
    if score_info is not None:
        blob = lzma.compress(
            __import__("json").dumps(score_info).encode("utf-8"), format=lzma.FORMAT_ALONE
        )
        buf.write(struct.pack("<i", len(blob)))
        buf.write(blob)
    return buf.getvalue()


def write(data, suffix, directory=None) -> str:
    d = directory or tempfile.mkdtemp(prefix="score_fixture_")
    os.makedirs(d, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="f_", suffix=suffix, dir=d)
    with os.fdopen(fd, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def synth_case(seed=7, n=300, step=125.0, keys=4, od=8.0, holds_every=37, miss_every=40, mods=0):
    """造一对（物件表, 回放帧）。偏移量固定一组，保证可复现。"""
    import random

    rnd = random.Random(seed)
    objects = []
    t = 1000.0
    for i in range(n):
        col = i % keys
        if holds_every and i % holds_every == 5:
            objects.append((t, col, t + step * 2))
        else:
            objects.append((t, col, None))
        t += step
    objects.sort()
    frames = []
    for i, (tt, col, end) in enumerate(objects):
        if miss_every and i % miss_every == 3:
            continue
        off = rnd.choice([-18, -9, -4, 0, 2, 6, 15, 33, 55])
        frames.append((tt + off, 1 << col))
        if end is not None:
            frames.append((end + rnd.choice([-20, 0, 8]), 0))
    return objects, frames
