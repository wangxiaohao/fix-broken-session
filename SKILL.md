---
name: fix-broken-session
description: >-
  诊断并自动修复"坏掉的"后台 agent session —— 从 agents view 重开时报 "No conversation
  found with session ID" / "[worker crashed (exit 1) — respawning…]" 崩溃循环，或 session
  找不到、无法恢复。根因是后台会话被搬进 git worktree 或在子目录启动后，job 记录
  (~/.claude/jobs/<id>/state.json) 里的 cwd/originCwd 与 transcript 实际所在目录对不上
  （claude-code issue #65216 worktree 崩溃循环 / #5768 cwd 软不匹配）；transcript 本身完好，
  坏的只是 resume 寻址。Use this skill whenever the user mentions a background / bg session
  that crashes or crash-loops on reopen, "session 找不到", "No conversation found with session
  ID", agents view 崩溃 / crash loop, "worker crashed (exit 1)" respawn, 后台会话无法重开 /
  恢复 / 复活, or asks to repair / fix / 修复 broken / stuck background agent sessions — even
  if they don't name the cause or mention worktree. 只改 state=done 的 job，活着的会话只报告
  绝不碰，改前自动备份可回滚。
---

# fix-broken-session

修复后台 agent session 因 cwd/transcript 目录错位而「重开崩溃 / 找不到」的问题。

## 背景（为什么会坏）

后台会话的对话记录（transcript `.jsonl`）存放在「按会话 cwd 编码」的 project 目录下：
`~/.claude/projects/<编码后的cwd>/<sessionId>.jsonl`。

当会话被 `EnterWorktree` 搬进 git worktree（`<repo>/.claude/worktrees/<branch>/`），或在某个
子目录里启动时，transcript 会写到对应那个目录的 project 目录下，但 job 记录
`~/.claude/jobs/<id>/state.json` 里的 `cwd`/`originCwd` 仍是父仓库 / 家目录。从 agents view
重开时，worker 用错误的 cwd 按 session ID 在错误 project 目录里查找 → 找不到：

- **worktree 类**（issue #65216）：`exit(1)` → supervisor respawn → 崩溃循环约 4 次后放弃，
  残留项还赖在 agents view 里，要 `Ctrl-X` 才清。
- **普通子目录类**（issue #5768）：一次性 "No conversation found with session ID"，不刷屏。

两类同根：`cwd` 和 transcript 真实目录对不上。**修法**：把 job 的 `cwd`/`originCwd` 改成
transcript 对应的真实目录，重开寻址就对上了。transcript 完好，崩溃也不会损坏它。

## 工作流：扫描 → 展示 → 自动修

引擎脚本：`scripts/fix_sessions.py`（纯本地、读 `~/.claude/jobs`，可用 `CLAUDE_JOBS_DIR` 覆盖）。

### 第 1 步：扫描并展示

先干跑诊断，**不改任何东西**：

```bash
python3 <skill_dir>/scripts/fix_sessions.py --scan
```

输出分三类，原样转述给用户：

- 🔧 **可修复**：`state=done` 且目标真实目录已解析出 —— 列出每个 `cwd: 旧 → 新`。
- ⏸️ **跳过（活着/未终结）**：`state` 非 done（`blocked`/`running` 等）。可能仍由守护进程
  持有（在跑或等输入），**绝不修改**；若用户确信某个已死且冷重开失败，按输出里的
  `cd <目录> && claude --resume <id>` 手动恢复。
- ❓ **解析不出**：`state=done` 但目标目录已不存在（如 worktree 已删，issue #57920）。
  transcript 完好，提示用户手动处理，不瞎猜改。

### 第 2 步：自动修复

若有「可修复」项，直接执行修复（本 skill 的默认行为就是扫描后自动修）：

```bash
python3 <skill_dir>/scripts/fix_sessions.py --fix
```

只想修某一个时加 `--job <jobid前缀>`。修完把 `已改 / 改失败(已回滚)` 结果转述给用户。

### 第 3 步：收尾说明

告诉用户：

- 已改的 job 现在从 **agents view 直接重开**即可，不会再 not-found。
- agents view 里若还留着旧的崩溃残留项，选中按 **`Ctrl-X`** 清掉。
- 每个被改的 job 原值都备份在同目录 `state.json.bak`，回滚：
  `cp ~/.claude/jobs/<id>/state.json.bak ~/.claude/jobs/<id>/state.json`

## 安全红线（脚本已强制，勿绕过）

- **只改 `state == "done"` 的 job。** `blocked`/`running`/有 inFlight 任务的一律只报告不碰 ——
  它们可能是活着的会话（例：一条 `blocked` 在等用户截图的会话由守护进程持有），改它的
  state.json 会和守护进程打架。
- **只在目标目录能可靠解析且真实存在时才改。** 解析优先级：① 读 transcript 自报的 cwd
  （唯一可靠法 —— project 目录编码不可逆，目录名含连字符如 `jdx-ka-ios` 无法反解）；
  ② `git worktree list` 精确反查；③ 解码启发式兜底。三者都过「重新编码后等于 project 目录」
  + 「目录存在」双校验。
- **改前必备份**（`state.json.bak`，已存在则不覆盖以保住最初原值），按行精确替换 `cwd`/
  `originCwd`、不整体重序列化，改后校验仍是合法 JSON 且两字段已更新，失败自动回滚。

## 何时不该用本 skill

- 会话只是 `blocked` 在等你输入（健康、活着）—— 那不是坏，去 `claude agents` attach 即可，
  本 skill 会把它归到「跳过」而非「修复」。
- transcript 文件本身丢失 —— 本 skill 不恢复对话数据，只修寻址。
