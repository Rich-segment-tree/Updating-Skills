#!/usr/bin/env python3
"""把 Skill-List.txt 里列出的 skill 文件夹同步到 skills/ 下。

清单格式：一行一个 skill，精确到文件夹（不是 SKILL.md 文件），例如

    https://github.com/appautomaton/document-SKILLs/tree/master/docx
    https://github.com/mattpocock/skills/tree/main/skills/productivity/grilling

也支持 GitLab 的 /-/tree/ 形式、GitHub 的 ?path= 查询形式，以及本地路径（便于本地测试）。
以 # 开头的行会被忽略，行尾 " #..." 视为注释。

同步方式：对每个来源仓库做一次浅克隆（--depth 1）+ sparse-checkout，
只检出清单指定的那一个文件夹，复制到 skills/<名称>/，随后清理临时克隆。
仓库其余部分不会落地到本仓库。

用法:
    python scripts/sync_skills.py             # 实际同步
    python scripts/sync_skills.py --dry-run   # 只解析、只打印
    python scripts/sync_skills.py --list 其他清单.txt
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIST = "Skill-List.txt"
SKILLS_DIR = "skills"
STATE_FILE = ROOT / "sync-state.json"
TMP_DIR = ROOT / ".sync-tmp"

# 避免 git 在无交互环境下等待输入，也避免读到 CI runner 的系统级配置
BASE_GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "echo",
    "GIT_ASKPASS_REQUIRE": "never",
}

IGNORE = shutil.ignore_patterns(
    ".git", ".github", "__pycache__", "*.pyc", ".DS_Store", "Thumbs.db", ".sync-tmp"
)


class SyncError(RuntimeError):
    pass


# ----------------------------------------------------------------- 清单解析


@dataclass
class Entry:
    raw: str                      # 原始行
    url: str                      # 仓库地址或本地路径
    rest: list[str]               # tree/ 之后的路径段（第一段很可能是分支名）
    name: str = ""                # 落盘目录名
    branch: str = ""              # 实际使用的分支（同步后回填）
    path: str = ""                # 实际使用的仓库内路径（同步后回填）

    @property
    def slug(self) -> str:
        """owner-repo，用于同名消歧。"""
        cleaned = re.sub(r"\.git$", "", self.url.rstrip("/\\"))
        parts = [p for p in re.split(r"[/\\:]", cleaned) if p and p not in ("https", "http")]
        return "-".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "repo")

    def resolve(self, heads: set[str], default_branch: str) -> tuple[str, str]:
        """在已知远端分支集合里，确定 (分支, 仓库内路径)。

        分支名可能含斜杠（feature/docs），所以从最长的前缀开始匹配，
        避免把 "main/skills/foo" 这种路径误当成分支名。
        """
        if not self.rest:
            return default_branch, ""
        for i in range(len(self.rest), 0, -1):
            branch = "/".join(self.rest[:i])
            if branch in heads:
                return branch, "/".join(self.rest[i:])
        raise SyncError(
            f"{self.url} 上没有这样的分支或路径: {'/'.join(self.rest)}\n"
            f"  远端存在的分支: {', '.join(sorted(heads)) or '（无）'}"
        )


TREE_RE = re.compile(r"^(?P<repo>.+?)/(?:-/)?(?:tree|blob)/(?P<rest>.+)$")


def parse_line(raw: str) -> Entry | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
    if not line:
        return None

    # ?path=... 形式（GitHub 搜索结果 / 目录页常见）
    q = re.search(r"[?&]path=([^&]+)", line)
    if q:
        path = unquote(q.group(1)).strip("/")
        url = re.sub(r"\?.*$", "", line)
        rest = path.split("/") if path else []
        return Entry(raw=line, url=url, rest=rest, name=Path(path).name or "skill")

    m = TREE_RE.match(line)
    if m:
        rest = [s for s in m.group("rest").strip("/").split("/") if s]
        if rest:
            return Entry(raw=line, url=m.group("repo").rstrip("/"), rest=rest, name=rest[-1])

    # 只有仓库地址：整个仓库当一个 skill
    url = re.sub(r"\.git$", "", line.rstrip("/"))
    return Entry(raw=line, url=url, rest=[], name=Path(url).name or "skill")


def read_text(path: Path) -> str:
    """读清单文本；兼容 Windows 记事本可能写出的 GBK 编码。"""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SyncError(f"无法识别 {path} 的编码，请另存为 UTF-8")


def parse_list(path: Path) -> list[Entry]:
    if not path.exists():
        raise SyncError(f"找不到清单文件: {path}")
    entries = [e for e in (parse_line(l) for l in read_text(path).splitlines()) if e]
    if not entries:
        raise SyncError(f"清单里没有任何有效条目（空文件或只有注释）: {path}")

    # 同名文件夹会互相覆盖，重名时加 owner-repo 前缀
    counts: dict[str, int] = {}
    for e in entries:
        counts[e.name] = counts.get(e.name, 0) + 1
    for e in entries:
        if counts[e.name] > 1:
            e.name = f"{e.slug}-{e.name}"
    return entries


# ------------------------------------------------------------------- git


def run_git(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise SyncError(f"git {' '.join(args)} 失败:\n{(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def git_env(url: str, token: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(BASE_GIT_ENV)
    host = re.match(r"https?://([^/]+)", url)
    if token and host and host.group(1) == "github.com":
        # 通过环境变量注入认证，token 不会出现在命令行或 .git/config 里
        env.update({
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.https://{host.group(1)}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {_b64(f'x-access-token:{token}')}",
        })
    return env


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def rmtree(path: Path) -> None:
    """删除目录；Windows 上 git 的对象文件是只读的，先清掉只读位。"""
    if not path.exists():
        return

    def retry(func, name, _exc):  # noqa: ANN001
        try:
            os.chmod(name, 0o700)
            func(name)
        except OSError:
            pass

    # 注意不能同时传 ignore_errors=True：它会覆盖掉重试回调
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # pragma: no cover
        shutil.rmtree(path, onerror=retry)


def remote_heads(entry: Entry, token: str | None, heads_cache: dict) -> tuple[set[str], str]:
    """列出远端分支名和默认分支（一次 ls-remote，结果缓存）。"""
    if entry.url in heads_cache:
        return heads_cache[entry.url]
    env = git_env(entry.url, token)
    out = run_git(["ls-remote", "--heads", entry.url], ROOT, env)
    heads: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            heads.add(parts[1][len("refs/heads/"):])
    default = "HEAD"
    try:
        sym = run_git(["ls-remote", "--symref", entry.url, "HEAD"], ROOT, env)
        for line in sym.splitlines():
            if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                default = line.split("refs/heads/")[1].split("\t")[0]
                break
    except SyncError:
        pass
    if default == "HEAD":
        default = "main" if "main" in heads else ("master" if "master" in heads else "")
        if not default and heads:
            default = sorted(heads)[0]
    result = (heads, default)
    heads_cache[entry.url] = result
    return result


def checkout(entry: Entry, token: str | None, cache: dict, heads_cache: dict) -> tuple[Path, str]:
    """取出 entry 指定的文件夹，返回 (工作区目录, commit sha)。

    同一个来源仓库的多个 skill 只克隆一次：cache 以仓库地址为键，
    命中后直接在已拉取的工作区里 `git checkout FETCH_HEAD -- <路径>`。

    不用 sparse-checkout：`git checkout FETCH_HEAD -- <路径>` 只往工作区
    写这一个目录，少一层配置，也不受 sparse 模式差异影响。
    """
    heads, default = remote_heads(entry, token, heads_cache)
    branch, path = entry.resolve(heads, default)
    env = git_env(entry.url, token)

    cached = cache.get(entry.url)
    if cached:
        workdir, sha = cached
        if path:
            tree = run_git(["ls-tree", "-d", "FETCH_HEAD", "--", path], workdir, env).strip()
            if not tree:
                raise SyncError(f"{entry.url} 的 {branch} 分支里没有文件夹 {path!r}")
        run_git(["checkout", "-q", "FETCH_HEAD", "--", *( [path] if path else ["."])], workdir, env)
        entry.branch, entry.path = branch, path
        return workdir, sha

    TMP_DIR.mkdir(exist_ok=True)
    workdir = TMP_DIR / f"skill-sync-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    workdir.mkdir()
    try:
        run_git(["init", "-q"], workdir, env)
        # 不转换换行符，保证同步下来的文件与上游逐字节一致
        run_git(["config", "core.autocrlf", "false"], workdir, env)
        run_git(["config", "core.eol", "lf"], workdir, env)
        run_git(["remote", "add", "origin", entry.url], workdir, env)

        ref = branch or "HEAD"
        run_git(["fetch", "--depth", "1", "--quiet", "origin", ref], workdir, env)
        sha = run_git(["rev-parse", "FETCH_HEAD"], workdir, env).strip()

        if path:
            tree = run_git(["ls-tree", "-d", "FETCH_HEAD", "--", path], workdir, env).strip()
            if not tree:
                raise SyncError(f"{entry.url} 的 {branch} 分支里没有文件夹 {path!r}")
        run_git(["checkout", "--quiet", "FETCH_HEAD", "--", *( [path] if path else ["."])], workdir, env)
    except SyncError:
        rmtree(workdir)
        raise

    entry.branch, entry.path = branch, path
    cache[entry.url] = (workdir, sha)
    return workdir, sha


# ------------------------------------------------------------------ 同步


def sync_one(entry: Entry, skills_dir: Path, token: str | None, dry_run: bool, cache: dict,
             heads_cache: dict) -> dict:
    if dry_run:
        print(f"  [dry-run] {entry.url} -> skills/{entry.name}/")
        return {"name": entry.name, "source": entry.raw, "branch": "", "path": "", "commit": "", "files": 0}

    workdir, sha = checkout(entry, token, cache, heads_cache)
    src = workdir / entry.path if entry.path else workdir
    dest = skills_dir / entry.name
    if dest.exists():
        rmtree(dest)
    shutil.copytree(src, dest, ignore=IGNORE, symlinks=False)

    files = [p for p in dest.rglob("*") if p.is_file()]
    if not any(p.name.lower() == "skill.md" for p in files):
        print(f"  ! 注意：{entry.name} 里没有 SKILL.md，可能不是标准 skill 文件夹", file=sys.stderr)
    print(f"  {entry.name}: {len(files)} 个文件, commit {sha[:8]}")
    return {
        "name": entry.name,
        "source": entry.raw,
        "branch": entry.branch,
        "path": entry.path,
        "commit": sha,
        "files": len(files),
    }


def load_state() -> dict[str, dict]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("entries", {})
    except (json.JSONDecodeError, AttributeError):
        print("! sync-state.json 无法解析，按空状态处理", file=sys.stderr)
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="同步 Skill-List.txt 中列出的 skill")
    parser.add_argument("--list", default=DEFAULT_LIST, help="清单文件（相对仓库根目录）")
    parser.add_argument("--out", default=SKILLS_DIR, help="输出目录（相对仓库根目录）")
    parser.add_argument("--dry-run", action="store_true", help="只解析，不落盘")
    args = parser.parse_args()

    os.chdir(ROOT)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    entries = parse_list(Path(args.list))
    skills_dir = Path(args.out)
    skills_dir.mkdir(exist_ok=True)

    print(f"共 {len(entries)} 个 skill 待同步")
    previous = load_state()

    results: dict[str, dict] = {}
    failed: list[str] = []
    cache: dict[str, tuple[Path, str]] = {}
    heads_cache: dict[str, tuple[set[str], str]] = {}
    try:
        for entry in entries:
            print(f"- {entry.name}")
            try:
                results[entry.name] = sync_one(entry, skills_dir, token, args.dry_run, cache, heads_cache)
            except SyncError as exc:
                failed.append(entry.name)
                print(f"  ✗ 失败: {exc}", file=sys.stderr)
    finally:
        # 每个来源仓库只克隆一次，用完统一清理
        for workdir, _sha in cache.values():
            rmtree(workdir)

    # 上次同步过、这次已从清单移除的目录 → 删除
    stale = sorted(set(previous) - set(results) - set(failed))
    for name in stale:
        target = skills_dir / name
        existed = target.is_dir()
        if existed and not args.dry_run:
            rmtree(target)
        print(f"  - 已从清单移除，{'删除' if existed else '跳过'} skills/{name}")

    if not args.dry_run:
        merged = dict(previous)
        merged.update(results)
        for name in stale:
            merged.pop(name, None)
        STATE_FILE.write_text(
            json.dumps({"entries": merged}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        try:
            TMP_DIR.rmdir()
        except OSError:
            pass

    print(f"完成：成功 {len(results)}，失败 {len(failed)}")
    if failed:
        print("失败条目: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
