"""更新说明的解析：关于页直接吃 CHANGELOG.md，所以切分规则要稳。"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import release_notes  # noqa: E402


SAMPLE = """# 更新记录

## 1.2.0（这个版本没有 release）

### 新增功能

- 甲
- 乙
（注：接着上一条的补充）

### 修复问题

- 丙

## 1.1.0

首个公开版本，能用了。

## 1.0.0

### 调整内容

- 丁
"""


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.versions = release_notes.parse(SAMPLE)

    def test_versions_in_order(self):
        self.assertEqual([v["version"] for v in self.versions], ["1.2.0", "1.1.0", "1.0.0"])

    def test_heading_note_split(self):
        self.assertEqual(self.versions[0]["note"], "（这个版本没有 release）")
        self.assertEqual(self.versions[1]["note"], "")

    def test_sections_and_items(self):
        first = self.versions[0]
        self.assertEqual([s["title"] for s in first["sections"]], ["新增功能", "修复问题"])
        self.assertEqual(first["sections"][0]["items"], ["甲", "乙（注：接着上一条的补充）"])
        self.assertEqual(first["sections"][1]["items"], ["丙"])

    def test_prose_only_version(self):
        # 没有 ### 的版本：整段话进 prose，不硬塞成条目
        second = self.versions[1]
        self.assertEqual(second["sections"], [])
        self.assertEqual(second["prose"], ["首个公开版本，能用了。"])

    def test_bullets_without_section(self):
        self.assertEqual(self.versions[2]["sections"][0]["title"], "调整内容")

    def test_crlf(self):
        parsed = release_notes.parse(SAMPLE.replace("\n", "\r\n"))
        self.assertEqual([v["version"] for v in parsed], ["1.2.0", "1.1.0", "1.0.0"])


class RealFileTest(unittest.TestCase):
    """真文件也过一遍：解析器改坏了这里会先响。"""

    def test_real_changelog(self):
        versions = release_notes.load()
        self.assertGreater(len(versions), 10, "CHANGELOG.md 至少应该有十几个版本")
        top = versions[0]
        self.assertRegex(top["version"], r"^\d+\.\d+\.\d+$")
        titles = [s["title"] for s in top["sections"]]
        # 补丁版（如 1.9.1）可以只有修复与调整，不强制有「新增功能」；
        # 但小节标题必须是这三类，写错标题页面就分不清了
        self.assertTrue(titles, "最新版本至少要有一个小节")
        self.assertLessEqual(set(titles), {"新增功能", "修复问题", "调整内容"}, titles)
        self.assertTrue(any(s["items"] for s in top["sections"]))

    def test_missing_file_is_empty(self):
        self.assertEqual(release_notes.load("不存在/CHANGELOG.md"), [])


if __name__ == "__main__":
    unittest.main()
