# fix-broken-session

<p align="right">
  <a href="./README.md">English</a> | <b>简体中文</b>
</p>

> 一个 Claude Code skill，用于诊断并自动修复「坏掉的」后台 agent session —— 从 agents view 重开时出现 `worker crashed (exit 1) — respawning…` 崩溃循环，或报 `No conversation found with session ID` 无法恢复的情况。

## 问题根因

Claude Code 把后台会话的对话记录（transcript `.jsonl`）存放在「按 cwd 编码」的 project 目录下：

```
~/.claude/projects/<编码后的cwd>/<sessionId>.jsonl
```

当会话被 `EnterWorktree` 搬进 git worktree、或在某个子目录里启动时，transcript 写到对应那个路径的 project 目录，但 job 记录 `~/.claude/jobs/<id>/state.json` 里的 `cwd`/`originCwd` 仍是父仓库 / 家目录。从 agents view 重开时，worker 在错误 project 目录里按 session ID 查找 → 找不到：

| 类型 | 症状 | 上游 Issue |
|------|------|-----------|
| Worktree 类 | `exit(1)` → supervisor 约重启 4 次 → 崩溃循环，残留项赖在 agents view 里要 `Ctrl-X` 清 | [#65216](https://github.com/anthropics/claude-code/issues/65216) |
| 普通子目录类 | 一次性 "No conversation found with session ID" | [#5768](https://github.com/anthropics/claude-code/issues/5768) |

transcript 本身**完好无损**，坏的只是 resume 寻址。修法：把 `state.json` 里的 `cwd`/`originCwd` 改成 transcript 真实所在目录。

## 安装

```bash
git clone https://github.com/wangxiaohao/fix-broken-session ~/.claude/skills/fix-broken-session
```

如果你安装了 `install-local-skill` skill，也可以：

```
/install-local-skill fix-broken-session
```

## 使用方式

### 作为 Claude Code Skill（推荐）

安装后，在 Claude Code 对话里描述问题即可，Claude 会自动调用：

> "后台会话崩溃循环"、"session 找不到"、"No conversation found with session ID"、"worker crashed"

### 直接命令行调用

```bash
SKILL_DIR=~/.claude/skills/fix-broken-session

# 第 1 步：扫描诊断，不改任何东西
python3 $SKILL_DIR/scripts/fix_sessions.py --scan

# 第 2 步：自动修复所有可修项
python3 $SKILL_DIR/scripts/fix_sessions.py --fix

# 只修某一个 job（按 ID 前缀匹配）
python3 $SKILL_DIR/scripts/fix_sessions.py --fix --job <jobid前缀>

# 输出机器可读 JSON
python3 $SKILL_DIR/scripts/fix_sessions.py --scan --json
```

### 输出分类

| 图标 | 类别 | 含义 |
|------|------|------|
| 🔧 | **可修复** | `state=done` 且目标目录已解析出，列出 `cwd: 旧 → 新` |
| ⏸️ | **跳过（活着/未终结）** | `state` 非 done，可能仍由守护进程持有，绝不碰 |
| ❓ | **解析不出** | `state=done` 但目标目录已不存在（如 worktree 已删） |

## 工作原理

### 三级目录解析（优先级从高到低）

1. **读 transcript 自报的 cwd** —— 从 `.jsonl` 里读 Claude Code 嵌入每条消息的 `cwd` 字段，重编码后与 project 目录名比对。这是唯一可靠方法：路径编码把 `/` 和 `.` 都变成 `-`，目录名含连字符（如 `jdx-ka-ios`）无法反解，只有 transcript 自报才精确。

2. **`git worktree list` 精确反查** —— 在 job 记录的 `cwd` 下跑 `git worktree list --porcelain`，逐一比对每个 worktree 路径编码后是否等于 project 目录名。

3. **解码启发式兜底** —— 把 `-` 换回 `/`（`--` 换 `/.`）得到候选路径。仅对目录名不含连字符的路径有效。

三种方法都须通过**双重校验**：重编码后等于 project 目录名，**且**目录真实存在，缺一不可。

### 安全红线（脚本内强制，不可绕过）

- **只改 `state == "done"` 的 job。** `blocked`/`running`/有 inFlight 任务的一律只报告不碰——它们可能是活着的会话，改 state.json 会和守护进程打架。
- **只在目标目录能可靠解析且真实存在时才改。** 解析不出的归入「解析不出」，不瞎猜。
- **改前必备份**（`state.json.bak`，已存在则不覆盖以保住最初原值）。按行精确替换，不整体重序列化。改后校验仍是合法 JSON 且两字段已更新，失败自动回滚。

### 回滚

每个被改的 job 都有备份，回滚：

```bash
cp ~/.claude/jobs/<id>/state.json.bak ~/.claude/jobs/<id>/state.json
```

## 修完后怎么做

1. 从 **agents view 直接重开**，不会再 not-found / 崩溃循环。
2. agents view 里若还留着旧的崩溃残留项，选中按 **`Ctrl-X`** 清掉。

## 何时不该用本 skill

- 会话只是 `blocked` 在等你输入（健康、活着）——去 `claude agents` attach 即可，本工具会把它归到「跳过」。
- transcript 文件本身丢失——本工具只修寻址，不恢复对话数据。

## 环境要求

- Python 3.6+，仅用标准库（`json`, `os`, `re`, `shutil`, `subprocess`）
- Claude Code 后台 agent 功能（需存在 `~/.claude/jobs/` 目录）

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `CLAUDE_JOBS_DIR` | `~/.claude/jobs` | 覆盖 jobs 目录，适合测试或隔离场景 |

## 开源协议

MIT
