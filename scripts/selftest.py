#!/usr/bin/env python3
"""sync_skills.py 的离线自检：不联网，只验证解析与失败隔离。

    python scripts/selftest.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sync_skills as s  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name} {detail}")


def eq(name: str, got, want) -> None:
    check(name, got == want, f"\n       得到 {got!r}\n       期望 {want!r}")


def main() -> int:
    print("解析 GitHub tree 链接")
    e = s.parse_line("https://github.com/appautomaton/document-SKILLs/tree/master/docx")
    eq("仓库地址", e.url, "https://github.com/appautomaton/document-SKILLs")
    eq("路径段", e.rest, ["master", "docx"])
    eq("名称", e.name, "docx")

    print("解析多级路径")
    e = s.parse_line("https://github.com/mattpocock/skills/tree/main/skills/productivity/grilling")
    eq("路径段", e.rest, ["main", "skills", "productivity", "grilling"])
    eq("名称", e.name, "grilling")

    print("分支名带斜杠时按已有分支解析")
    e = s.parse_line("https://github.com/o/r/tree/feature/docs/skills/foo")
    branch, path = e.resolve({"feature/docs", "main"}, "main")
    eq("分支", branch, "feature/docs")
    eq("路径", path, "skills/foo")

    print("普通分支解析")
    e = s.parse_line("https://github.com/o/r/tree/main/a/b")
    eq("解析", e.resolve({"main"}, "main"), ("main", "a/b"))

    print("分支不存在时报错，而不是把路径当分支")
    e = s.parse_line("https://github.com/o/r/tree/main/nope")
    try:
        e.resolve({"other"}, "other")
        check("应抛错", False)
    except s.SyncError as exc:
        check("给出可用分支提示", "other" in str(exc), str(exc))

    print("只有仓库地址 → 整个仓库")
    e = s.parse_line("https://github.com/o/r")
    eq("解析", e.resolve({"main"}, "main"), ("main", ""))

    print("?path= 与 GitLab 形式")
    e = s.parse_line("https://github.com/o/r?path=skills/foo")
    eq("名称", e.name, "foo")
    e = s.parse_line("https://gitlab.com/o/r/-/tree/main/skills/bar")
    eq("GitLab 路径段", e.rest, ["main", "skills", "bar"])

    print("注释与空行")
    eq("注释行忽略", s.parse_line("# hello"), None)
    eq("空行忽略", s.parse_line("   "), None)
    e = s.parse_line("https://github.com/o/r/tree/main/x  # 备注")
    eq("行尾注释被剥离", e.name, "x")

    print("同名 skill 自动加前缀")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "list.txt"
        p.write_text(
            "https://github.com/a/one/tree/main/x\n"
            "https://github.com/b/two/tree/main/x\n"
            "https://github.com/c/three/tree/main/y\n",
            encoding="utf-8",
        )
        entries = s.parse_list(p)
        eq("重名加前缀", [e.name for e in entries], ["a-one-x", "b-two-x", "y"])

    print("GBK 编码清单也能读")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "gbk.txt"
        p.write_bytes("https://github.com/o/r/tree/main/x  # 中文注释\n".encode("gbk"))
        eq("条目数", len(s.parse_list(p)), 1)

    print("空清单报错")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "empty.txt"
        p.write_text("# 只有注释\n", encoding="utf-8")
        try:
            s.parse_list(p)
            check("应抛错", False)
        except s.SyncError:
            check("空清单被拒绝", True)

    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败: {', '.join(FAILS)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
