"""osu! 曲库索引：按 MD5 自动找到回放对应的谱面（以及它的音频）。

设计要点（2026-10-17 改版，起因：用户反馈"启动后卡在解析回放很久"）：
  1. **索引落盘**：把每个 .osu 的 (大小, mtime, 三个 MD5) 缓存到 JSON，
     下次启动直接读，不再每次把所有谱面重算一遍。
  2. **增量**：只有新增/改动过的文件才重新算 MD5。
  3. **可选早退**：按 MD5 查找时可以先扫一遍"已知"的条目，再决定要不要补扫。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field

from .beatmap import AUDIO_EXTS, compute_md5_variants, long_path, parse_osu_file, resolve_audio
from .osu_dirs import (
    _explicit_roots,
    default_export_roots,
    default_lazer_file_roots,
    default_songs_roots,
    detected_songs_roots,
)

CACHE_VERSION = 4
# 缓存条目达到这个数才走"直接读缓存、不扫目录"的快速启动；
# 小库扫一遍本来就不慢，保留逐文件校验更稳（改了文件要能重新哈希）。
FAST_CACHE_MIN = 200

# 超过 20 星的难度黑名单，由 _dataset/build_star_index.py 生成。
# 只按 (bid, Version) 精确排除，不能按图包整包排除：同一个图包里其他难度要照常可用。
_HIGH_STAR: dict[int, set[str]] | None = None


def _high_star_map() -> dict[int, set[str]]:
    global _HIGH_STAR
    if _HIGH_STAR is not None:
        return _HIGH_STAR
    out: dict[int, set[str]] = {}
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "data", "star_over20.json")
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        for item in payload.get("entries") or []:
            bid = int(item.get("bid") or 0)
            version = str(item.get("version") or "").strip().lower()
            if bid > 0 and version:
                out.setdefault(bid, set()).add(version)
    except (OSError, ValueError, TypeError, AttributeError):
        out = {}
    _HIGH_STAR = out
    return out


def _is_high_star(full: str, high: dict[int, set[str]]) -> bool:
    """这个 .osu 是否在 20 星黑名单里。读文件头 4KB 就够，不解析整张谱。"""
    if not high:
        return False
    try:
        with open(long_path(full), "r", encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
    except OSError:
        return False
    bid_match = re.search(r"^BeatmapID:\s*(\d+)", head, re.M)
    ver_match = re.search(r"^Version:\s*(.*)$", head, re.M)
    if not bid_match or not ver_match:
        return False
    try:
        bid = int(bid_match.group(1))
    except ValueError:
        return False
    if bid not in high:
        return False
    return ver_match.group(1).strip().lower() in high[bid]


def _looks_like_osu(path: str) -> bool:
    """lazer 的文件库用哈希当文件名（无扩展名），靠内容辨认 .osu。"""
    try:
        with open(long_path(path), "rb") as f:
            head = f.read(64)
    except OSError:
        return False
    return b"osu file format" in head


def _listdir(path: str) -> list[str]:
    try:
        return os.listdir(long_path(path))
    except OSError:
        return []


def _in_lazer_store(path: str) -> bool:
    """是否在 lazer 的 files 存储里（哈希文件名、目录里没有同捆音频）。"""
    return os.sep + "files" + os.sep in path.lower().replace("/", os.sep)


def _audio_score(path: str) -> int:
    """这个谱面路径"能拿到音频"的打分，用于同 MD5 有多份时挑更优的那份。

    3 = 目录里就有音频；2 = 有目录结构（stable 的 Songs / lazer 导出），只是这份可能缺音频；
    1 = lazer files 存储里的哈希文件 —— 那种目录里绝不会有同捆音频。
    """
    if any(os.path.splitext(f)[1].lower() in AUDIO_EXTS for f in _listdir(os.path.dirname(path))):
        return 3
    return 1 if _in_lazer_store(path) else 2


@dataclass
class LibraryEntry:
    path: str
    md5_raw: str
    md5_lf: str
    md5_crlf: str
    size: int
    mtime: float
    # 搜索用的预处理：文件名与父目录名的小写形式。
    # 以前每次搜索都对 1900 多条各做两次 basename + lower（含路径拆分），
    # 挪到建索引时算一次，搜索循环里只剩两次字符串包含判断。
    name_lc: str = ""
    parent_lc: str = ""


def _search_names(path: str) -> tuple[str, str]:
    """(文件名小写, 父目录名小写)。取不到就给空串，不让一条坏路径炸掉整次索引。"""
    try:
        return os.path.basename(path).lower(), os.path.basename(os.path.dirname(path)).lower()
    except (ValueError, OSError):
        return "", ""


def _stamp_dir(path: str, deep: bool = False) -> tuple:
    """一个目录的指纹：条目数 + 最新 mtime。

    deep=True 给 lazer 的 files 库用：它按 <x>/<xx>/<哈希> 分三层，
    新下载的图落在已经存在的第二层目录里，第一层 mtime 根本不变，
    只看表层就会一直认为"曲库没变化"。多看一层是 256 次 stat，几十毫秒。
    """
    try:
        names = os.listdir(long_path(path))
    except OSError:
        return (path, -1, 0.0)
    # 改名不一定改变文件 mtime。目录名和每项时间也纳入快照。
    fingerprint = hashlib.blake2s(digest_size=16)
    latest = 0.0
    for name in sorted(names):
        try:
            stat = os.stat(long_path(os.path.join(path, name)))
            latest = max(latest, stat.st_mtime)
            fingerprint.update(os.fsencode(name))
            fingerprint.update(str((stat.st_size, stat.st_mtime_ns)).encode("ascii"))
        except OSError:
            continue
    if not deep:
        return (path, len(names), latest, fingerprint.hexdigest())

    count = 0
    total = 0.0
    for name in names:
        sub = os.path.join(path, name)
        try:
            for sub2 in os.listdir(long_path(sub)):
                try:
                    total += os.stat(long_path(os.path.join(sub, sub2))).st_mtime
                    count += 1
                except OSError:
                    continue
        except OSError:
            continue
    return (path, len(names), latest, count, round(total, 1), fingerprint.hexdigest())


def _entry_for(full: str, cache: dict[str, LibraryEntry], sniff: bool = False,
               st: os.stat_result | None = None) -> tuple[LibraryEntry | None, bool]:
    """算（或复用）一个 .osu 的索引条目。返回 (entry, 是否新算了哈希)。

    复用条件同时比大小和 mtime：只比一个的话，改图但没改大小（换难度名）会被漏掉。
    st 由遍历时顺手带过来：在 Windows 上每次 os.stat 都是实打实的一次系统调用，
    几千个文件加起来就是一两秒。
    """
    if st is None:
        try:
            st = os.stat(long_path(full))
        except OSError:
            return None, False
    hit = cache.get(full)
    if hit is not None and hit.size == st.st_size and hit.mtime == st.st_mtime:
        return hit, False
    if sniff and not _looks_like_osu(full):
        return None, False
    try:
        hashes = compute_md5_variants(full)
    except OSError:
        return None, False
    name_lc, parent_lc = _search_names(full)
    return (
        LibraryEntry(
            path=full,
            md5_raw=hashes["raw"],
            md5_lf=hashes["lf"],
            md5_crlf=hashes["crlf"],
            size=st.st_size,
            mtime=st.st_mtime,
            name_lc=name_lc,
            parent_lc=parent_lc,
        ),
        True,
    )


def _iter_tree(root: str):
    """遍历目录树，产出 (路径, stat)。用 scandir 顺手取 stat，避免再 stat 一遍。"""
    stack = [root]
    while stack:
        cur = long_path(stack.pop())
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            yield e.path, e.stat(follow_symlinks=False)
                    except OSError:
                        continue
        except OSError:
            continue


def _scan_regular(scan_root: str, cache: dict[str, LibraryEntry],
                  on_tick=None) -> tuple[list[LibraryEntry], list[bool]]:
    """普通目录树：直接按 .osu 扩展名收。"""
    found: list[LibraryEntry] = []
    hashed: list[bool] = []
    if not scan_root or not os.path.isdir(long_path(scan_root)):
        return found, hashed
    for full, st in _iter_tree(scan_root):
        if not full.lower().endswith(".osu"):
            continue
        entry, did_hash = _entry_for(full, cache, st=st)
        if entry is None:
            continue
        found.append(entry)
        hashed.append(did_hash)
        # 只把"认出来的谱面"报给进度条：按走过的文件报的话，一首歌的音频、图片、
        # 视频都会算进去，两千张图能报出一万多，和最后那个张数对不上。
        if on_tick is not None:
            on_tick(1)
    return found, hashed


def _scan_lazer_store(store_root: str, cache: dict[str, LibraryEntry],
                      skip: dict[str, tuple[int, float]] | None = None,
                      seen: set[str] | None = None,
                      on_tick=None) -> tuple[list[LibraryEntry], list[bool]]:
    """lazer 的 files 存储：哈希文件名、无扩展名，只能按内容辨认。

    超长图/新图往往只存在于这里（用户在 lazer 里玩，谱面不落在 Songs），
    不索引它的话回放永远提示"曲库里没有这张谱面"。

    skip 是负缓存（见 `_load_cache_file`）：这里几千个文件绝大多数是音频和图片，
    每次重扫都打开闻一遍要一两秒。大小和时间都没变就直接跳过。
    """
    found: list[LibraryEntry] = []
    hashed: list[bool] = []
    if not store_root or not os.path.isdir(long_path(store_root)):
        return found, hashed
    for full, st in _iter_tree(store_root):
        if seen is not None:
            seen.add(full)
        if full.lower().endswith((".osu", ".osk", ".osr")):
            continue  # 正常命名的交给普通扫描，免得同一份文件被索引两遍
        if skip is not None:
            prev = skip.get(full)
            if prev and prev[0] == st.st_size and prev[1] == st.st_mtime:
                continue
        entry, did_hash = _entry_for(full, cache, sniff=True, st=st)
        if entry is None:
            if skip is not None:
                skip[full] = (st.st_size, st.st_mtime)
            continue
        found.append(entry)
        hashed.append(did_hash)
        if on_tick is not None:
            on_tick(1)
    return found, hashed


def _resolve_md5_conflicts(entries: list[LibraryEntry]) -> dict[str, LibraryEntry]:
    """同一个 MD5 可能在「stable 的 Songs」和「lazer 的 files」里各有一份。

    files 那份是单独存放的哈希文件、目录里没有同捆音频 —— 让它占位的话，
    回放就永远拿不到音频。所以冲突时优先挑"目录里有音频"的那份。
    """
    by_md5: dict[str, LibraryEntry] = {}
    for e in entries:
        for key in (e.md5_raw, e.md5_lf, e.md5_crlf):
            prev = by_md5.get(key)
            if prev is None or _audio_score(e.path) > _audio_score(prev.path):
                by_md5[key] = e
    return by_md5


def _load_cache_file(cache_path: str, root: str) -> tuple[dict[str, LibraryEntry], dict[str, tuple[int, float]], tuple]:
    """读落盘索引，返回（条目, 已确认不是谱面的文件）。

    第二项是"负缓存"：lazer 的 files 库里有几千个音频、图片、视频，
    每次重扫都要挨个打开闻一遍是不是 .osu，光这一步就一两秒。
    记下"这个文件不是谱面"，下次大小和时间都没变就跳过。
    """
    if not cache_path or not os.path.isfile(cache_path):
        return {}, {}, ()
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:  # noqa: BLE001
        return {}, {}, ()
    if data.get("version") != CACHE_VERSION or data.get("root") != root:
        return {}, {}, ()
    skipped: dict[str, tuple[int, float]] = {}
    for item in data.get("skipped") or []:
        try:
            skipped[item["p"]] = (int(item["size"]), float(item["mtime"]))
        except (KeyError, TypeError, ValueError):
            continue
    out: dict[str, LibraryEntry] = {}
    for item in data.get("files", []):
        try:
            name_lc, parent_lc = _search_names(item["p"])
            out[item["p"]] = LibraryEntry(
                path=item["p"],
                md5_raw=item["raw"],
                md5_lf=item["lf"],
                md5_crlf=item["crlf"],
                size=int(item["size"]),
                mtime=float(item["mtime"]),
                name_lc=name_lc,
                parent_lc=parent_lc,
            )
        except (KeyError, TypeError, ValueError):
            continue
    stamp = data.get("stamp") or []
    return out, skipped, tuple(tuple(x) if isinstance(x, list) else x for x in stamp)


def _save_cache_file(cache_path: str, lib: "Library") -> None:
    """整份覆盖写。先写 .tmp 再 replace，读的一方不会看到半个文件。"""
    if not cache_path:
        return
    data = {
        "version": CACHE_VERSION,
        "root": lib.root,
        "builtAt": lib.built_at,
        "stamp": lib._stamp_at,
        "files": [
            {"p": e.path, "raw": e.md5_raw, "lf": e.md5_lf, "crlf": e.md5_crlf, "size": e.size, "mtime": e.mtime}
            for e in lib.entries
        ],
        # 负缓存：确认过不是谱面的文件，下次别再打开闻一遍
        "skipped": [
            {"p": path, "size": size, "mtime": mtime}
            for path, (size, mtime) in lib._skipped.items()
        ],
    }
    tmp = ""
    try:
        folder = os.path.dirname(cache_path) or "."
        os.makedirs(long_path(folder), exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=long_path(folder),
            prefix=".lib.", suffix=".tmp", delete=False,
        ) as f:
            tmp = f.name
            json.dump(data, f, ensure_ascii=False)
        os.replace(long_path(tmp), long_path(cache_path))
    except OSError:
        if tmp:
            try:
                os.remove(long_path(tmp))
            except OSError:
                pass


@dataclass
class Library:
    root: str = ""
    entries: list[LibraryEntry] = field(default_factory=list)
    built_at: float = 0.0
    scanned_files: int = 0
    reused_files: int = 0
    hashed_files: int = 0
    build_ms: float = 0.0
    _by_md5: dict[str, LibraryEntry] = field(default_factory=dict, repr=False)
    _meta_cache: dict[str, dict] = field(default_factory=dict, repr=False)
    _audio_cache: dict[str, str] = field(default_factory=dict, repr=False)
    _set_audio_cache: dict[str, str] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    # 上次扫描时的曲库指纹与缓存路径：用来判断"这中间有没有下过新图"
    _stamp_at: tuple = field(default=(), repr=False)
    _cache_path: str = field(default="", repr=False)
    # 扫过但不是谱面的文件 → (大小, mtime)，见 _load_cache_file 的说明
    _skipped: dict[str, tuple[int, float]] = field(default_factory=dict, repr=False)
    # 建索引的实时进度：扫描期间页面拿它画进度条。
    # 目录里的文件总数事先不知道（要遍历完才知道），所以只报"已看过多少个文件"，
    # 进度条走不确定动画，不做假百分比。
    progress: dict = field(default_factory=lambda: {"building": False, "scanned": 0, "entries": 0},
                           repr=False)

    # ---- 构建 -----------------------------------------------------------
    def build(self, root: str, force: bool = False, cache_path: str = "") -> None:
        global _LAST_BUILD
        with self._lock:
            started = time.time()
            if not force and self.root == root and self.entries and (time.time() - self.built_at) < 3600:
                return

            # force 只表示"别管 TTL，现在重建"，不是"把所有文件重新哈希一遍"。
            # 缓存按 (路径, 大小, mtime) 复用，重建基本只剩目录遍历；
            # 丢掉缓存会让每次刷新都花四秒多去哈希几千个文件，而它们几乎全没变。
            cached, skipped, old_stamp = _load_cache_file(cache_path, root)
            self._skipped = skipped

            # 只复用与上次完整扫描指纹一致的索引。重启期间的移动或删除必须触发重扫。
            if (not force and len(cached) >= FAST_CACHE_MIN and old_stamp
                    and old_stamp == self._stamp(root)):
                entries = list(cached.values())
                self.root = root
                self.entries = entries
                self._by_md5 = _resolve_md5_conflicts(entries)
                self._meta_cache = {}
                self._audio_cache = {}
                self._set_audio_cache = {}
                self.built_at = time.time()
                self.scanned_files = len(entries)
                self.reused_files = len(entries)
                self.hashed_files = 0
                self.build_ms = (time.time() - started) * 1000
                self._cache_path = cache_path
                self._stamp_at = old_stamp
                self.progress = {"building": False, "scanned": len(entries),
                                 "entries": len(entries)}
                _LAST_BUILD = self.built_at
                return

            # 扫描期间页面会轮询这个字典画进度条；结束后保留最后的值，方便前端读到"已完成"
            self.progress = {"building": True, "scanned": 0, "entries": len(self.entries)}
            try:
                entries, stats = self._scan_all(root, cached)
            finally:
                self.progress["building"] = False
            by_md5 = _resolve_md5_conflicts(entries)

            self.root = root
            self.entries = entries
            self.progress["entries"] = len(entries)
            self._by_md5 = by_md5
            self._meta_cache = {}
            self._audio_cache = {}
            self._set_audio_cache = {}
            self.built_at = time.time()
            self.scanned_files, self.reused_files, self.hashed_files = stats
            self.build_ms = (time.time() - started) * 1000
            self._cache_path = cache_path
            self._stamp_at = self._stamp()
            _save_cache_file(cache_path, self)
            _LAST_BUILD = self.built_at

    def _tick(self, n: int = 1) -> None:
        """扫描回调：累加"已经认出多少张谱面"。

        注意这个数**不是走过的文件数**：一首歌的音频、背景图、视频都不算，
        否则两千张图的曲库会报出一万多，和右上角最后的张数对不上（用户会以为漏扫）。

        读的一方在 HTTP 线程，这里只做一次 int 自增，靠 GIL 就够安全，
        不必再抢 self._lock（build 期间它已经被占着，再抢会死锁）。
        """
        p = self.progress
        if p.get("building"):
            p["scanned"] = int(p.get("scanned") or 0) + n

    def _sources(self, root: str) -> list[tuple[str, bool]]:
        """这次扫描会走到的全部目录，按（目录, 是否按内容辨认）给出。

        `_scan_all` 和 `_stamp` 必须看同一批目录：只看主根的话，
        lazer 新下载的图落在 files/ 里、父目录 mtime 不变，指纹就一直"没变化"，
        索引永远不会刷新，导入回放就一直提示"曲库里没有这张谱面"。
        """
        out: list[tuple[str, bool]] = []
        seen: set[str] = set()

        def add(path: str, sniff: bool) -> None:
            if not path:
                return
            # 同一个目录常常既是"玩家手填的"又是"自动探测到的"（比如手动填了
            # 曲库路径，而那个路径本来就在探测结果里）。不去重就会扫两遍：
            # 索引里多出一整份重复条目，右上角的谱面数也跟着虚高。
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                return
            seen.add(key)
            out.append((path, sniff))

        add(root, False)
        main = os.path.abspath(root or "")
        # 玩家显式指定的其它根（设置页同时填了 stable 和 lazer）
        for extra in _explicit_roots():
            if os.path.abspath(extra) != main:
                add(extra, False)
        # 主根本身是自动探测到的曲库时，其它探测到的曲库也一起收
        defaults = detected_songs_roots()
        if any(main == os.path.abspath(d) for d in defaults):
            for extra in defaults:
                if os.path.abspath(extra) != main:
                    add(extra, False)
        for extra in default_export_roots():
            if os.path.abspath(extra) != main:
                add(extra, False)
        for store in default_lazer_file_roots():
            add(store, True)
        return out

    def _scan_all(self, root: str, cached: dict[str, LibraryEntry]) -> tuple[list[LibraryEntry], tuple[int, int, int]]:
        """扫多处来源，返回（条目, (总数, 复用数, 新算哈希数)）。

        除了主根，还会扫 lazer 的导出目录与 files 存储：只在 lazer 里玩的人的谱面
        根本不在 Songs 下，漏掉就会永远提示"曲库里没有这张谱面"。
        这两处与主根是**不同种类的存储**，所以无条件合并；
        而"其它 Songs 根"只在主根本身就是自动探测到的曲库时才合并（见下面的注释）。
        """
        entries: list[LibraryEntry] = []
        counts = [0, 0, 0]   # scanned / reused / hashed

        def collect(found: list[LibraryEntry], did_hashes: list[bool]) -> None:
            for entry, did_hash in zip(found, did_hashes):
                entries.append(entry)
                counts[0] += 1
                counts[2 if did_hash else 1] += 1

        # 来源清单与 _stamp 共用一份，避免"指纹看的地方"和"实际扫的地方"慢慢对不上
        seen: set[str] = set()
        for path, sniff in self._sources(root):
            if sniff:
                collect(*_scan_lazer_store(path, cached, skip=self._skipped, seen=seen,
                                           on_tick=self._tick))
            else:
                collect(*_scan_regular(path, cached, on_tick=self._tick))
        # 负缓存只留这次还见到的文件：lazer 删掉的图会一直留在里面，越积越多
        if seen:
            self._skipped = {p: v for p, v in self._skipped.items() if p in seen}
        # 扫描阶段就把 20 星以上的观赏图排掉：精确到 (bid, 难度名)，同包其他难度不受影响。
        high = _high_star_map()
        if high:
            entries = [e for e in entries if not _is_high_star(e.path, high)]
        return entries, (counts[0], counts[1], counts[2])

    # ---- 新鲜度 ---------------------------------------------------------
    def _stamp(self, root: str = "") -> tuple:
        """曲库的指纹，用来判断"该不该重扫"。

        必须和 `_sources()` 看同一批目录：只看主根的话，lazer 新下载的图落在
        `files/<x>/<xx>/` 里，`Songs` 一点动静都没有，指纹就一直说"没变化"，
        索引永远不刷新 —— 导入回放也就一直提示"曲库里没有这张谱面"。
        """
        root = root or self.root
        if not root:
            return ()
        marks = [root]
        for path, sniff in self._sources(root):
            marks.append(_stamp_dir(path, deep=sniff))
        return tuple(marks)

    def ensure_fresh(self) -> bool:
        """曲库有变化就重建索引，返回是否重建了。

        用户的真实路径：网页里推了一张图给他 → 他去下载 → 打完导出回放 → 拖回来分析，
        这时 `Songs` 里已经有这张图，但索引是 1 小时前建的（build 里有 TTL），
        于是一直提示"曲库里没有这张谱面"。分析前调一次这个就够了。
        """
        if not self.root or not self.entries:
            return False
        if self._stamp() == self._stamp_at:
            return False
        self.build(self.root, force=True, cache_path=self._cache_path)
        return True

    # ---- 查询 -----------------------------------------------------------
    def find(self, md5: str) -> LibraryEntry | None:
        if not md5:
            return None
        key = md5.lower()
        found = self._by_md5.get(key)
        if found and self.root:
            try:
                st = os.stat(long_path(found.path))
                stale = st.st_size != found.size or st.st_mtime != found.mtime
            except OSError:
                stale = True
            if stale:
                self.build(self.root, force=True, cache_path=self._cache_path)
                found = self._by_md5.get(key)
        return found

    # ---- 音频 -----------------------------------------------------------
    def find_audio(self, path: str) -> str:
        """给定谱面路径，尽量找到能用的音频；找不到返回空串。

        分三步：
          1. 谱面自己的目录（同捆音频，可能是 mp3/ogg/…，扩展名不一定和 AudioFilename 一致）；
          2. 同图集（BeatmapSetID 相同）的其他谱面目录 —— lazer 的 files 存储里
             每个文件单独按哈希存放、没有同捆音频，只能去别处借；
          3. 曲名 + 艺术家相同的其他谱面目录（有些目录名不带 set id）。
        结果按路径缓存，同一次分析不会重复读盘。
        """
        if not path:
            return ""
        cached = self._audio_cache.get(path)
        if cached is not None:
            return cached
        found = ""
        try:
            bm = parse_osu_file(path)
            found = bm.audio_path
            if not found:
                set_id = str(bm.meta.get("BeatmapSetID") or "").strip()
                if set_id and set_id not in ("0", "-1"):
                    found = self._audio_of_set(set_id)
            if not found:
                found = self._audio_of_title(bm.title, bm.artist)
        except Exception:  # noqa: BLE001
            found = ""
        self._audio_cache[path] = found
        return found

    def _audio_of_set(self, set_id: str) -> str:
        """按 BeatmapSetID 找同图集里任意一张谱面的音频。

        stable/lazer 的 Songs 目录名通常以「set id + 空格 + 曲名」开头，
        所以拿目录名去匹配即可，不必把每张谱面都解析一遍。
        """
        cached = self._set_audio_cache.get(set_id)
        if cached is not None:
            return cached
        found = ""
        seen: set[str] = set()
        for e in self.entries:
            parent = os.path.basename(os.path.dirname(e.path))
            if parent in seen:
                continue
            seen.add(parent)
            if not (parent == set_id or parent.startswith(set_id + " ")):
                continue
            got = resolve_audio(os.path.dirname(e.path))
            if got:
                found = got
                break
        self._set_audio_cache[set_id] = found
        return found

    def _audio_of_title(self, title: str, artist: str) -> str:
        """按「曲名 + 艺术家」找同图集的音频（给目录名里没有 set id 的情况兜底）。"""
        key = (title or "").strip().lower() + "|" + (artist or "").strip().lower()
        if not key.strip("|"):
            return ""
        cached = self._set_audio_cache.get(key)
        if cached is not None:
            return cached
        found = ""
        seen: set[str] = set()
        for e in self.entries:
            parent = os.path.basename(os.path.dirname(e.path)).lower()
            if parent in seen:
                continue
            seen.add(parent)
            if (title or "").lower() not in parent or (artist or "").lower() not in parent:
                continue
            got = resolve_audio(os.path.dirname(e.path))
            if got:
                found = got
                break
        self._set_audio_cache[key] = found
        return found

    def _meta(self, entry: LibraryEntry) -> dict:
        """谱面的（artist/title/difficulty）元数据，带内存缓存。

        lazer 存储里的文件名是哈希，按文件名搜索完全搜不到，
        只能解析内容。这里解析一次就缓存，后续搜索不再读盘。
        """
        meta = self._meta_cache.get(entry.path)
        if meta is not None:
            return meta
        meta = {}
        try:
            bm = parse_osu_file(entry.path)
            meta = {
                "artist": (bm.artist or "").lower(),
                "title": (bm.title or "").lower(),
                "difficulty": (bm.difficulty_name or "").lower(),
                "keys": bm.keys,
            }
        except Exception:  # noqa: BLE001
            meta = {}
        self._meta_cache[entry.path] = meta
        return meta

    def search(self, query: str, limit: int = 30) -> list[LibraryEntry]:
        q = (query or "").strip().lower()
        if not q:
            return self.entries[:limit]
        hits = []
        late: list[LibraryEntry] = []
        for e in self.entries:
            name = e.name_lc or os.path.basename(e.path).lower()
            parent = e.parent_lc or os.path.basename(os.path.dirname(e.path)).lower()
            if q in name or q in parent:
                hits.append(e)
                continue
            # 哈希文件名（lazer 存储）按不到名字，交给元数据解析（有缓存，不贵）
            if len(name) >= 40 and "." not in name:
                late.append(e)
        if len(hits) < limit:
            for e in late:
                meta = self._meta(e)
                if q in meta.get("title", "") or q in meta.get("artist", "") or q in meta.get("difficulty", ""):
                    hits.append(e)
                    if len(hits) >= limit:
                        break
        return hits[:limit]

    def stats(self) -> dict:
        return {
            "root": self.root,
            "count": len(self.entries),
            "builtAt": self.built_at,
            "scanned": self.scanned_files,
            "reused": self.reused_files,
            "hashed": self.hashed_files,
            "buildMs": round(self.build_ms, 1),
        }


# 进程内单例（服务端只跑一个曲库索引）
_LIB = Library()
_CACHE_PATH = ""
# 最近一次真正重建索引的时间。server 用它判断"这次分析里是不是重扫了曲库"，
# 好在日志里留一句 —— 找不到谱面时静默扫一遍，事后排查会看不见线索。
# 只通过 last_build_at() 读：外部直接改这个数会让「重扫过没有」的判断失真。
_LAST_BUILD = 0.0


def last_build_at() -> float:
    """最近一次建索引完成的时刻（Unix 秒）。没建过时返回 0。"""
    return _LAST_BUILD


def set_cache_path(path: str) -> None:
    global _CACHE_PATH
    _CACHE_PATH = path


def get_library(root: str | None = None, force: bool = False) -> Library:
    """取曲库索引。

    root 为空时用默认根并复用单例；传入自定义根时**建一个临时实例**，
    避免一次"指定错的目录"把全局缓存和目标覆盖掉。
    """
    if root:
        # 单例还没建过（或根相同）→ 用单例，这样能享受落盘缓存；
        # 只有"另一个目录"才建临时实例，避免污染。
        if not _LIB.root or os.path.abspath(root) == os.path.abspath(_LIB.root):
            _LIB.build(root, force=force, cache_path=_CACHE_PATH)
            return _LIB
        tmp = Library()
        tmp.build(root, force=force, cache_path="")
        return tmp
    # force 时即使已有条目也重建：调用方通常是因为"找不着这张谱面"才来的，
    # 条目在不在并不代表它是最新的。
    if force or not _LIB.entries:
        roots = default_songs_roots()
        if roots:
            _LIB.build(roots[0], force=force, cache_path=_CACHE_PATH)
    return _LIB


def progress_snapshot() -> dict:
    """当前索引进度。**不触发构建** —— 页面在扫描期间轮询它画进度条，
    要是这里顺手调一次 get_library()，等于把建索引又排一次队。
    """
    p = _LIB.progress
    return {
        "ok": True,
        "building": bool(p.get("building")),
        "scanned": int(p.get("scanned") or 0),
        "entries": int(p.get("entries") or len(_LIB.entries)),
    }


def reset_library() -> None:
    """丢掉进程内索引，下次 get_library() 会按新的根重建。

    玩家在网页上改了游戏目录后必须调用：否则单例还指着旧目录，
    新设的路径看起来"不生效"。在原单例的锁内就地重置，避免后台扫描与重置
    互相覆盖缓存文件。
    """
    with _LIB._lock:
        _LIB.root = ""
        _LIB.entries = []
        _LIB.built_at = 0.0
        _LIB.scanned_files = 0
        _LIB.reused_files = 0
        _LIB.hashed_files = 0
        _LIB.build_ms = 0.0
        _LIB._by_md5 = {}
        _LIB._meta_cache = {}
        _LIB._audio_cache = {}
        _LIB._set_audio_cache = {}
        _LIB._stamp_at = ()
        _LIB._cache_path = ""
        _LIB._skipped = {}
        _LIB.progress = {"building": False, "scanned": 0, "entries": 0}
