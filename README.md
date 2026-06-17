# fix-broken-session

A Claude Code skill that diagnoses and automatically fixes broken background agent sessions — those that crash-loop with `"worker crashed (exit 1) — respawning…"` or fail with `"No conversation found with session ID"` when reopened from the agents view.

## The Problem

Claude Code stores background session transcripts under a **cwd-encoded** project directory:

```
~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl
```

When a session is moved into a git worktree via `EnterWorktree`, or started inside a subdirectory, the transcript lands in the project directory matching **that** path — but the job record at `~/.claude/jobs/<id>/state.json` still holds the parent repo / home directory as `cwd`/`originCwd`. On reopen, the worker looks for the session ID in the wrong project directory → not found:

| Variant | Symptom | Upstream Issue |
|---------|---------|----------------|
| Worktree | `exit(1)` → supervisor respawns ~4 times → crash loop, residual item stuck in agents view | [#65216](https://github.com/anthropics/claude-code/issues/65216) |
| Subdirectory | One-shot "No conversation found with session ID" | [#5768](https://github.com/anthropics/claude-code/issues/5768) |

The transcript itself is **intact** — only the resume addressing is broken. The fix: patch `cwd`/`originCwd` in `state.json` to match where the transcript actually lives.

## Installation

This skill is designed for the [Claude Code](https://claude.ai/code) CLI. Install it as a local skill:

```bash
# Clone into your Claude Code skills directory
git clone https://github.com/wangxiaohao/fix-broken-session ~/.claude/skills/fix-broken-session
```

Or use the `install-local-skill` skill if you have it:

```
/install-local-skill fix-broken-session
```

## Usage

### As a Claude Code Skill (recommended)

Once installed, just describe the problem in your Claude Code session:

> "my background session is crash-looping", "session 找不到", "No conversation found with session ID"

Claude Code will automatically invoke the skill.

### Direct CLI Usage

```bash
SKILL_DIR=~/.claude/skills/fix-broken-session

# Step 1: Scan only — diagnose without changing anything
python3 $SKILL_DIR/scripts/fix_sessions.py --scan

# Step 2: Fix all fixable sessions
python3 $SKILL_DIR/scripts/fix_sessions.py --fix

# Fix a single job (by ID prefix)
python3 $SKILL_DIR/scripts/fix_sessions.py --fix --job <jobid-prefix>

# Machine-readable JSON output
python3 $SKILL_DIR/scripts/fix_sessions.py --scan --json
```

### Output Categories

| Icon | Category | Meaning |
|------|----------|---------|
| 🔧 | **Fixable** | `state=done`, target directory resolved — shows `cwd: old → new` |
| ⏸️ | **Skipped (live)** | `state` is not `done` — may be held by the daemon, never touched |
| ❓ | **Unresolvable** | `state=done` but target directory no longer exists (e.g. worktree deleted) |

## How It Works

### Resolution Strategy (3-tier, highest confidence first)

1. **Transcript self-report** — reads the `.jsonl` transcript and extracts the `cwd` field that Claude Code embeds in every message. Re-encodes it and verifies it matches the project directory name. This is the only reliable method because the path encoding (`/` and `.` → `-`) is irreversible for paths containing hyphens (e.g. `jdx-ka-ios` cannot be un-decoded).

2. **`git worktree list`** — runs `git worktree list --porcelain` from the job's recorded `cwd` and checks each worktree path against the encoded project directory.

3. **Decode heuristic** — falls back to replacing `-` with `/` (and `--` with `/.`). Only reliable for paths without hyphens in directory names.

All three tiers require **double verification**: re-encode the candidate path → must equal the project directory name, **and** the directory must physically exist.

### Safety Guarantees (enforced in script, not bypassable)

- **Only patches `state == "done"` jobs.** Sessions with `blocked`, `running`, or in-flight tasks are reported but never written — they may be live sessions held by the daemon.
- **Only patches when the target directory is reliably resolved and exists.** Ambiguous or missing targets are reported as "unresolvable" — no guessing.
- **Backs up before patching** (`state.json.bak`; never overwrites an existing backup to preserve the original). Uses line-level regex replacement (not full re-serialization) to avoid touching unrelated fields. Validates the result is legal JSON with updated fields; auto-rolls back on failure.

### Rollback

Every patched job has a backup:

```bash
cp ~/.claude/jobs/<id>/state.json.bak ~/.claude/jobs/<id>/state.json
```

## After Fixing

1. Reopen the session from **agents view** — it will resume normally without crashing.
2. If a crashed residual item is still visible in agents view, select it and press **`Ctrl-X`** to clear it.

## When NOT to Use This

- The session is `blocked` waiting for your input (healthy, alive) — go to `claude agents` and attach. This script will correctly classify it as "skipped".
- The transcript file itself is missing — this tool fixes addressing only, not data recovery.

## Requirements

- Python 3.6+
- No third-party dependencies (stdlib only: `json`, `os`, `re`, `shutil`, `subprocess`)
- Claude Code with background agents (`~/.claude/jobs/` directory)

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CLAUDE_JOBS_DIR` | `~/.claude/jobs` | Override jobs directory (useful for testing/isolation) |

## License

MIT
