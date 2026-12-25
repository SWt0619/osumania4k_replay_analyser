"""把分析结果渲染成一个自包含的 HTML 报告（样式、脚本、数据全内嵌）。

exe 版的"把回放拖到 exe 上"用它；以后要加别的导出入口（命令行、脚本）也走这一份，
避免每个入口各拼一套 HTML，改一处样式要满仓库找。
"""

from __future__ import annotations

import html as html_mod
import os
import re

from .. import paths
from . import json_safe


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _safe_js(code: str) -> str:
    """把 </script 转义掉：JS 注释/字符串里出现这串会把 <script> 提前闭合（踩过）。"""
    return code.replace("</script", "<\\/script").replace("</SCRIPT", "<\\/SCRIPT")


def _safe_css(code: str) -> str:
    return code.replace("</style", "<\\/style").replace("</STYLE", "<\\/STYLE")


def build_report_html(data: dict) -> str:
    """把 index.html 变成"没有服务也能看"的单文件报告。"""
    page = _read(os.path.join(paths.WEB_DIR, "index.html"))
    css = _read(os.path.join(paths.WEB_DIR, "css", "app.css"))
    charts = _read(os.path.join(paths.WEB_DIR, "js", "charts.js"))
    player = _read(os.path.join(paths.WEB_DIR, "js", "player.js"))
    ui = _read(os.path.join(paths.WEB_DIR, "js", "ui.js"))
    offline = _read(os.path.join(paths.WEB_DIR, "js", "offline.js"))

    # 样式内联
    page = re.sub(
        r'<link rel="stylesheet" href="[^"]*">',
        lambda m: "<style>\n" + _safe_css(css) + "\n</style>",
        page,
        count=1,
    )
    # 去掉所有外部脚本。这里必须匹配任意属性顺序：段位估算那个标签是
    # `<script type="module" src=...>`，只认 `<script src=` 会把它漏在报告里，
    # 离线打开时它去请求 /static/js/…，控制台留一条加载失败。
    # （段位估算依赖服务端接口与 ES module，本来就不进单文件报告。）
    page = re.sub(r'<script\b[^>]*\bsrc="[^"]*"[^>]*>\s*</script>\s*', "", page)

    # 离线报告无法访问 /static/img/logo.svg，把品牌图标直接内联成 data URI
    logo_path = os.path.join(paths.WEB_DIR, "img", "logo.svg")
    if os.path.isfile(logo_path):
        import base64

        logo_b64 = base64.b64encode(_read(logo_path).encode("utf-8")).decode("ascii")
        page = page.replace("/static/img/logo.svg", "data:image/svg+xml;base64," + logo_b64)

    # 报告里不需要的在线交互控件：空状态、导入按钮、曲库状态条、在线页签与对比/跟打按钮。
    # 按 id / data-tab 匹配、只给起始标签补 hidden，避免因 class 变动漏掉。
    for element_id in ("emptyState", "btnImport", "libChip", "judgeToggle", "btnHelp",
                       "btnCompare", "btnPlayalong", "btnHideLowConf", "playerControls"):
        page = re.sub(r'(<[a-z]+\b[^>]*\bid="%s")' % element_id,
                      r'\1 hidden', page, count=1)
    for tab_name in ("progress", "finder", "settings"):
        page = re.sub(r'(<button\b[^>]*\bdata-tab="%s")' % tab_name,
                      r'\1 hidden', page, count=1)

    payload = (
        json_safe.dumps(data, separators=(",", ":"))
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    scripts = (
        "<script>window.REPORT_DATA = " + payload + ";</script>\n"
        "<script>\n" + _safe_js(charts) + "\n</script>\n"
        "<script>\n" + _safe_js(player) + "\n</script>\n"
        "<script>\n" + _safe_js(ui) + "\n</script>\n"
        "<script>\n" + _safe_js(offline) + "\n</script>\n"
    )
    page = page.replace("</body>", scripts + "</body>")

    title = "%s - %s [%s] · 回放分析" % (
        data["beatmap"]["artist"],
        data["beatmap"]["title"],
        data["beatmap"]["difficulty"],
    )
    # 必须用 lambda：曲名/难度里包含 \o/、\1 等反斜杠时，re.sub 字符串替换会抛 re.error
    safe_title = "<title>" + html_mod.escape(title) + "</title>"
    page = re.sub(r"<title>.*?</title>", lambda _m: safe_title, page, count=1)
    return page


def safe_report_name(data: dict) -> str:
    """报告文件名里的曲名部分：去掉 Windows 不允许的字符，并限长。"""
    name = "%s - %s" % (data["beatmap"]["artist"], data["beatmap"]["title"])
    return re.sub(r'[\\/:*?"<>|]', "_", name)[:60]
