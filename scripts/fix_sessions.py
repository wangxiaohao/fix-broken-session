#!/usr/bin/env python3
"""
fix_sessions.py —— 诊断并修复"坏掉的"后台 agent session。

背景（claude-code 已知 bug）:
  后台会话被搬进 git worktree、或在子目录里启动后，job 记录 ~/.claude/jobs/<id>/state.json
  里的 cwd/originCwd 会和 transcript 实际所在的 project 目录对不上。从 agents view 重开时
  worker 用错误 cwd 按 session ID 查找 → "No conversation found with session ID" → exit(1)
  崩溃循环（worktree 类，issue #65216），或一次性 not-found（普通子目录类，issue #5768）。
  transcript 本身完好，坏的只是 resume 寻址。修法：把 job 的 cwd/originCwd 改成 transcript
  对应的真实目录。

安全红线（脚本内强制）:
  - 只改 state == "done" 的 job。blocked/running/queued 等可能仍由守护进程持有（等输入/在跑），
    一律只报告、绝不写入 —— 避免误伤活着的会话。
  - 只在能解析出"真实存在的目标目录"时才改；解析不出（如 worktree 已删）只报告，不瞎猜。
  - 改前整文件备份到 state.json.bak（已存在则不覆盖，保住最初原值）；按行精确替换 cwd/originCwd，
    不整体重序列化；改后校验仍是合法 JSON 且两字段已更新，失败则自动回滚。

用法:
  python3 fix_sessions.py            # 默认 = --scan：只诊断报告，不改任何东西
  python3 fix_sessions.py --scan
  python3 fix_sessions.py --fix      # 自动修所有"可修"项（done + 目标可解析）
  python3 fix_sessions.py --fix --job <jobid>   # 只修指定 job
  python3 fix_sessions.py --json     # 机器可读 JSON（配 --scan/--fix 皆可）
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

HOME = os.path.expanduser("~")
# 默认扫描真实 jobs 目录；CLAUDE_JOBS_DIR 可覆盖（测试/隔离用）。
JOBS = os.environ.get("CLAUDE_JOBS_DIR") or os.path.join(HOME, ".claude", "jobs")

TERMINAL_OK = {"done"}  # 仅这些状态允许写入；其余只报告


def encode_path(p: str) -> str:
    """复刻 claude-code 的 project 目录编码：'/' 和 '.' 都映射成 '-'。"""
    return (p or "").replace("/", "-").replace(".", "-")


def git_worktrees(repo: str):
    """repo 下所有 live worktree 绝对路径（含主工作树）。失败返回 []。"""
    try:
        out = subprocess.run(
            ["git", "-C", repo, "worktree", "list", "--porcelain"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return []
    if out.returncode != 0:
        return []
    return [ln[len("worktree "):].strip()
            for ln in out.stdout.splitlines() if ln.startswith("worktree ")]


def decode_candidates(project_dir: str):
    """对 transcript 的 project 目录名给出候选真实路径（解码 '-'，'--' 视为 '/.'）。"""
    cands = []
    cands.append(project_dir.replace("--", "/.").replace("-", "/"))  # '.claude' 等隐藏段
    cands.append(project_dir.replace("-", "/"))                       # 朴素全 '-'→'/'
    seen, uniq = set(), []
    for c in cands:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def cwd_from_transcript(link: str, want_project_dir: str):
    """
    从 transcript JSONL 读它自报的真实 cwd —— claude-code 每条消息都记 cwd。
    这是唯一可靠的解析法：project 目录编码把 '/' '.' 都变 '-' 又不转义目录名里的 '-'，
    所以无法从目录名反解（'jdx-ka-ios' 会被错拆成 'jdx/ka/ios'）。
    返回 encode 后等于 want_project_dir 的那个 cwd（一个会话可能切过多个 cwd），否则 None。
    """
    if not os.path.isfile(link):
        return None
    seen = set()
    try:
        with open(link, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if '"cwd"' not in line:        # 快速跳过无 cwd 的行
                    continue
                try:
                    c = json.loads(line).get("cwd")
                except Exception:
                    continue
                if not c or c in seen:
                    continue
                seen.add(c)
                if encode_path(c) == want_project_dir:
                    return c                    # 精确命中即停
    except Exception:
        return None
    return None


def resolve_target(cwd: str, project_dir: str, link: str):
    """
    解析 transcript project 目录对应的真实目录。返回 (path, how) 或 (None, None)。
    how ∈ {'transcript','git-worktree','decoded'}，优先级从高到低。
    一律「重新编码后等于 project_dir」+「目录真实存在」双校验，杜绝瞎猜误改。
    """
    c = cwd_from_transcript(link, project_dir)   # 1. transcript 自报（精确，含连字符也对）
    if c and os.path.isdir(c) and encode_path(c) == project_dir:
        return c, "transcript"
    for wt in git_worktrees(cwd):                # 2. git worktree list 精确反查
        if encode_path(wt) == project_dir:
            return wt, "git-worktree"
    for cand in decode_candidates(project_dir):  # 3. 解码启发式（仅无连字符目录名有效）
        if os.path.isdir(cand) and encode_path(cand) == project_dir:
            return cand, "decoded"
    return None, None


def scan():
    """扫描所有 job，分类返回 fixable / live / unresolvable / ok 列表。"""
    fixable, live, unresolvable = [], [], []
    if not os.path.isdir(JOBS):
        return fixable, live, unresolvable
    for entry in sorted(os.listdir(JOBS)):
        sf = os.path.join(JOBS, entry, "state.json")
        if not os.path.isfile(sf):
            continue
        try:
            d = json.load(open(sf, encoding="utf-8"))
        except Exception:
            continue
        link = d.get("linkScanPath") or ""
        if not link:
            continue
        cwd = d.get("cwd") or ""
        state = d.get("state", "?")
        sid = d.get("resumeSessionId") or d.get("sessionId") or ""
        name = d.get("name") or ""
        project_dir = os.path.basename(os.path.dirname(link))
        if encode_path(cwd) == project_dir:
            continue  # cwd 与 transcript 目录一致，resume 正常

        target, how = resolve_target(cwd, project_dir, link)
        item = {
            "job_id": entry, "state": state, "sid": sid, "name": name,
            "cwd": cwd, "origin": d.get("originCwd") or "", "link": link,
            "transcript_exists": os.path.isfile(link),
            "project_dir": project_dir, "target": target, "how": how,
            "is_worktree": "worktrees" in project_dir,
            "state_file": sf,
        }
        if state not in TERMINAL_OK or (d.get("inFlight") or {}).get("tasks", 0) > 0:
            live.append(item)            # 可能活着 → 只报告
        elif target:
            fixable.append(item)         # done + 目标可解析 → 可修
        else:
            unresolvable.append(item)    # done 但目标解析不出 → 只报告
    return fixable, live, unresolvable


def patch_job(item) -> bool:
    """把一个 fixable item 的 cwd/originCwd 改成 target。成功返回 True。"""
    sf, target = item["state_file"], item["target"]
    bak = sf + ".bak"
    if not os.path.exists(bak):
        shutil.copy2(sf, bak)
    raw = open(sf, encoding="utf-8").read()
    pat = re.compile(r'(?P<pre>^\s*"(?:cwd|originCwd)":\s*)"[^"]*"(?P<post>,?\s*)$', re.M)
    new = pat.sub(lambda m: f'{m.group("pre")}"{target}"{m.group("post")}', raw)
    try:
        dd = json.loads(new)
        assert dd.get("cwd") == target and dd.get("originCwd") == target
    except Exception:
        return False  # 不写入，原文件保持不动
    open(sf, "w", encoding="utf-8").write(new)
    return True


def human_report(fixable, live, unresolvable, did_fix=False):
    if not (fixable or live or unresolvable):
        print("✅ 未发现 cwd/transcript 不匹配的坏 session，一切正常。")
        return
    if fixable:
        verb = "已修复" if did_fix else "可修复"
        print(f"🔧 {verb} {len(fixable)} 个（state=done，目标目录已解析）:\n")
        for h in fixable:
            mark = "✓ 已改" if (did_fix and h.get("_patched")) else (
                "✗ 改失败(已回滚)" if did_fix else "待改")
            print(f"── job {h['job_id']}  [{mark}]  {h['name']}")
            print(f"   session : {h['sid']}")
            print(f"   cwd     : {h['cwd']}  →  {h['target']}  ({h['how']})")
            print(f"   备份    : {os.path.basename(h['state_file'])}.bak")
            print()
    if live:
        print(f"⏸️  跳过 {len(live)} 个活着/未终结的（只报告，绝不动）:\n")
        for h in live:
            print(f"── job {h['job_id']}  [state={h['state']}]  {h['name']}")
            print(f"   cwd≠transcript 目录，但非 done（可能守护进程在持有/等输入），不改。")
            if h["target"]:
                print(f"   若它确已死且要冷重开失败：进 {h['target']} 后 claude --resume {h['sid']}")
            print()
    if unresolvable:
        print(f"❓ {len(unresolvable)} 个 done 但目标目录解析不出（如 worktree 已删 → issue #57920）:\n")
        for h in unresolvable:
            print(f"── job {h['job_id']}  {h['name']}")
            print(f"   transcript: {h['link']}"
                  f"{'' if h['transcript_exists'] else '  ⚠️ 文件不存在'}")
            print(f"   project_dir={h['project_dir']} 无对应真实目录；transcript 完好，需手动处理。")
            print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="只诊断（默认）")
    ap.add_argument("--fix", action="store_true", help="自动修复可修项")
    ap.add_argument("--job", help="只处理指定 jobid")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    fixable, live, unresolvable = scan()
    if a.job:
        flt = lambda L: [x for x in L if x["job_id"].startswith(a.job)]
        fixable, live, unresolvable = flt(fixable), flt(live), flt(unresolvable)

    did_fix = False
    if a.fix:
        did_fix = True
        for h in fixable:
            h["_patched"] = patch_job(h)

    if a.json:
        strip = lambda L: [{k: v for k, v in x.items() if k != "state_file"} for x in L]
        print(json.dumps({
            "fixable": strip(fixable), "live": strip(live),
            "unresolvable": strip(unresolvable), "did_fix": did_fix,
        }, ensure_ascii=False, indent=2))
    else:
        human_report(fixable, live, unresolvable, did_fix)

    if did_fix:
        failed = [h for h in fixable if not h.get("_patched")]
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
