---
name: catch-up-agent
description: >-
  Catch up on what another coding agent (Claude Code, Antigravity, Codex,
  OpenCode, Gemini CLI) has been doing in the current workspace. Use whenever
  the user asks to catch up, sync up, or see what another agent did recently
  (e.g., "catch up with what claude has been doing", "what did antigravity just
  do", "sync with codex").
---

# Catch Up With Another Agent

Never rely on `git log` alone. Deploys, release builds, device/emulator tests,
failed attempts, and decisions agreed with the user often live only in the
other agent's transcript or memory — and older doc lines (such as "needs
deploy") can go stale once the action actually ran.

Always read the other agent's transcript first, then cross-check it against git
and workspace state.

## 1. Extract the Other Agent's Recent Session

Run the bundled zero-dependency script [scripts/catchup.py](./scripts/catchup.py)
against the current workspace. Resolve the script path relative to this
`SKILL.md` file.

```bash
# Catch up on a specific agent (claude | antigravity | codex | opencode | gemini | all)
python3 <skill-dir>/scripts/catchup.py --agent claude --cwd "$PWD"

# See which agents/sessions exist for this workspace first
python3 <skill-dir>/scripts/catchup.py --list --cwd "$PWD"

# Skip your own active conversation when catching up on another Antigravity session
python3 <skill-dir>/scripts/catchup.py --agent antigravity --exclude-session <your-conv-id> --cwd "$PWD"
```

What `catchup.py` extracts (strictly read-only):
- **Claude Code:** Up to the last 2 compacted summaries (`isCompactSummary`) plus
  all trailing user/assistant turns and recent project `memory/*.md` notes.
- **Antigravity:** Up to the last 2 `CHECKPOINT` compaction summaries (fetched
  untruncated from `transcript_full.jsonl` when truncated) plus trailing
  `USER_INPUT` and visible `PLANNER_RESPONSE` turns.
- **Codex:** Matching `rollout-*.jsonl` for the workspace, readable user and
  assistant messages, and any compaction markers.
- **OpenCode:** Read-only query against `opencode.db` (`session_v2` and legacy
  `session` schemas) including `compaction` summaries and trailing turns.
- **Gemini CLI:** Matching project chat JSON/JSONL under `~/.gemini/tmp/`.

If `--compacts 2` still leaves an earlier deploy or build unclear, re-run with
`--compacts 3` or `--turns 50`. If no transcript exists for the named agent,
say so explicitly before falling back to git.

## 2. Cross-Check Against Repo & Local State

Verify what the transcript claims against ground truth:
- `git status -sb` and `git log -n 20 --oneline` (and `git fetch` if remote
  state matters).
- Diff project decision/history docs (e.g., `AGENTS.md`, `CLAUDE.md`,
  `docs/history.md`) across the commits made by the other agent.
- Compare local build/dist artifacts against `HEAD` so you know which commits
  are already packaged vs only on the branch.
- Note any live state mentioned in the transcript: deployed servers, running
  emulators or background servers, restored settings, or DB backups.

## 3. Serve a Plainspoken Handoff

Write plainly and directly — no hype, no filler, and no wall of internal class
or file paths unless a path adds concrete value.

Organize by **current status**, not raw commit order:

1. **Already built and live** — release builds cut, deploys actually executed
   (correcting any stale "needs deploy" doc notes), and real-device timings or
   measurements.
2. **Built and pushed since the last build** — what's on the branch that isn't
   packaged or deployed yet, described in user-visible behavior with its key
   scope rules and fallbacks.
3. **What happened on device / emulator / runtime** — what worked end-to-end,
   **the catch / what didn't work**, and what is only covered by unit tests.
4. **Current state & what's open** — clean vs dirty repo, running emulators or
   stopped servers, saved memory notes or backups, and open/deferred decisions.

End with one short, direct question asking where the user wants to pick up.
