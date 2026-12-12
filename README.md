# Updating-Skills

一个“skill 订阅仓库”：在 `Skill-List.txt` 里列出想要的 skill 文件夹，GitHub Actions 每天自动把它们同步到 `skills/` 并提交。

## 怎么用

1. 编辑 [`Skill-List.txt`](Skill-List.txt)，一行一个 skill，**精确到文件夹**（不要写到 `SKILL.md`）：

   ```
   https://github.com/appautomaton/document-SKILLs/tree/master/docx
   https://github.com/mattpocock/skills/tree/main/skills/productivity/grilling
   ```

   - 只有仓库地址时，整个仓库会被当成一个 skill（要求根目录有 `SKILL.md`）。
   - 支持 GitLab 的 `/-/tree/` 和 `?path=` 形式。
   - `#` 开头的行是注释；行尾 ` # ...` 也是注释。

2. 提交并推送。之后不用再管，每天北京时间 00:00 自动更新。

3. 想在 Actions 页面立刻手动跑一次：Actions → Sync Skills → Run workflow。

## 同步结果

- 每个 skill 复制到 `skills/<文件夹名>/`，文件夹名取自清单里 URL 的最后一段。
- 不同仓库出现同名文件夹时，自动加 `owner-repo` 前缀区分（例如 `mattpocock-skills-grilling`）。
- 从清单里删掉的行，下次同步时对应的 `skills/` 目录会被删除。
- `sync-state.json` 记录每个 skill 的来源、分支、commit 和文件数，是删除逻辑的依据，不要手改。

## 需要的仓库设置

- **Settings → Actions → General → Workflow permissions** 选 **Read and write permissions**，
  否则 workflow 无法把同步结果推回来。
- 只用公开仓库时，内置的 `GITHUB_TOKEN` 够用。要同步**私有仓库**，在
  Settings → Secrets and variables → Actions 建一个 `SYNC_TOKEN`（classic PAT 勾 `repo`，或
  fine-grained PAT 给对方仓库 `Contents: Read`）。脚本会优先用它。

## 本地运行

```bash
python scripts/sync_skills.py --dry-run   # 只看会拉什么，不落盘
python scripts/sync_skills.py             # 实际同步
python scripts/selftest.py                # 离线自检（不联网）
```

本地跑也会改写 `skills/` 和 `sync-state.json`，注意先 `git status` 看一眼。

## 实现要点

- 每个来源仓库做一次 `--depth 1` 浅克隆，再用 `git checkout FETCH_HEAD -- <路径>`
  只取出目标文件夹；同一仓库的多个 skill 共享一次克隆。仓库其余内容不会进入本仓库。
- 先用 `git ls-remote --heads` 拿到真实分支名再解析路径，所以分支名带斜杠（如 `feature/docs`）也不会解析错；路径写错会直接报错而不是拉下整个仓库。
- 设置 `core.autocrlf=false`，同步下来的文件与上游逐字节一致，不会在 Windows 上被改成 CRLF。
- 单个条目失败不影响其他条目，workflow 会以失败退出提醒你；已同步好的 skill 不会被误删。

## 注意

同步下来的 skill 是上游的副本。本仓库里改这些文件，下次同步会被覆盖——要改请去上游改。
