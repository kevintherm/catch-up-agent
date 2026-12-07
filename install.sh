#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_NAME="catch-up-agent"
SKILL_SRC="$REPO_DIR/skills/$SKILL_NAME"

# Target skill directories per agent.
# ~/.agents/skills is shared by Antigravity and the Agent Skills standard.
ALL_TARGETS=(
  "$HOME/.agents/skills"
  "$HOME/.claude/skills"
  "$HOME/.codex/skills"
  "$HOME/.gemini/skills"
  "$HOME/.config/opencode/skills"
)

MODE="auto"
if [[ "${1:-}" == "--all" ]]; then
  MODE="all"
elif [[ "${1:-}" == "--uninstall" ]]; then
  MODE="uninstall"
elif [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  cat <<'EOF'
Usage: ./install.sh [--all | --uninstall]

  (default)    Symlink catch-up-agent into detected agent skill dirs (~/.agents, ~/.claude, ~/.codex, ~/.gemini, ~/.config/opencode)
  --all        Create and symlink into all supported agent skill dirs
  --uninstall  Remove catch-up-agent symlinks installed by this script
EOF
  exit 0
fi

link_target() {
  local base="$1"
  local dest="$base/$SKILL_NAME"
  mkdir -p "$base"
  if [[ -L "$dest" ]]; then
    rm "$dest"
  elif [[ -e "$dest" ]]; then
    echo "skip: $dest already exists and is not a symlink (remove it manually to link)"
    return 0
  fi
  ln -s "$SKILL_SRC" "$dest"
  echo "linked: $dest -> $SKILL_SRC"
}

unlink_target() {
  local base="$1"
  local dest="$base/$SKILL_NAME"
  if [[ -L "$dest" ]]; then
    rm "$dest"
    echo "removed: $dest"
  fi
}

for target in "${ALL_TARGETS[@]}"; do
  if [[ "$MODE" == "uninstall" ]]; then
    unlink_target "$target"
    continue
  fi
  parent="$(dirname "$target")"
  if [[ "$MODE" == "all" || -d "$parent" || -d "$target" ]]; then
    link_target "$target"
  fi
done
