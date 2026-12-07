# catch-up-agent

> You disloyal bastard. I know you've got a few mistresses (agents) in your pocket that you freely switch between at any moment.

An installable cross-agent skill that lets any coding agent catch up on what another coding agent has been doing in your workspace — by reading its actual session transcripts, compacted summaries, and memory notes instead of guessing from `git log`.

When you jump between **Claude Code**, **Antigravity**, **Codex**, **OpenCode**, or **Gemini CLI**, `git log` misses half the story: deploys that already ran, builds already cut, runtime findings, dead ends, and decisions made in chat. `catch-up-agent` bundles a zero-dependency transcript reader (`catchup.py`) and a structured handoff protocol so the next agent picks up right where the last one left off.

## Supported Agents

| Agent | Local session source | Compaction support |
|---|---|---|
| **Claude Code** | `~/.claude/projects/<encoded-cwd>/*.jsonl` + `memory/` | Full `isCompactSummary` blocks + trailing turns + recent memory notes |
| **Antigravity** | `~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript.jsonl` | Full `CHECKPOINT` summaries (auto-expanded from `transcript_full.jsonl`) + trailing turns |
| **Codex** | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` | Readable user/assistant turns + encrypted compaction markers |
| **OpenCode** | `~/.local/share/opencode/opencode.db` (read-only SQLite, v1 & v2) | `compaction` summaries + trailing user/assistant text parts |
| **Gemini CLI** | `~/.gemini/tmp/<project-hash>/chats/*.json(l)` | Best-effort chat history & summary messages |

## Install

### Option 1: Agent Skills CLI (`skills.sh`)

```bash
npx skills add kevintherm/catch-up-agent
```

### Option 2: Local symlink installer (all detected agents at once)

```bash
git clone https://github.com/kevintherm/catch-up-agent.git
cd catch-up-agent
./install.sh          # links into detected ~/.agents, ~/.claude, ~/.codex, ~/.gemini, ~/.config/opencode
./install.sh --all    # creates and links into every supported agent skills dir
```

### Option 3: Claude Code Plugin

This repo includes `.claude-plugin/marketplace.json` and `.claude-plugin/plugin.json`, so it can also be added directly as a Claude Code plugin marketplace.

## Usage

Once installed, just ask your active agent naturally (exact wording isn't required):

- *"Catch up with what Claude has been doing"*
- *"Sync up with Antigravity's last session"*
- *"What did Codex just do in this repo?"*

### Running the extractor directly

```bash
# List matching sessions across all agents for the current directory
python3 skills/catch-up-agent/scripts/catchup.py --list

# Dump the latest Claude Code session (last 2 compacted summaries + trailing turns + memory)
python3 skills/catch-up-agent/scripts/catchup.py --agent claude --cwd /path/to/repo

# Dump the latest Antigravity session, skipping your active conversation ID
python3 skills/catch-up-agent/scripts/catchup.py --agent antigravity --exclude-session <id>

# Structured JSON output
python3 skills/catch-up-agent/scripts/catchup.py --agent all --json
```

All reads are strictly read-only. Zero external Python dependencies (Python 3.9+ stdlib only).

## Development & Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
