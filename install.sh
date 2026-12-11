#!/usr/bin/env bash
# Zero-sudo user-space installer for oma-use (Omarchy Linux / Hyprland)
# Usage:
#   ./install.sh [--with-deps]
#   curl -fsSL https://raw.githubusercontent.com/0xkaitou/oma-use/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/0xkaitou/oma-use/main/install.sh | bash -s -- --with-deps

set -euo pipefail

WITH_DEPS=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-deps) WITH_DEPS=true; shift ;;
    -h|--help)
      echo "Usage: install.sh [--with-deps]" >&2
      echo "  --with-deps  Also install missing optional Omarchy packages (e.g. sway for oma-use bg)" >&2
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

REPO_URL="${OMA_USE_REPO_URL:-https://github.com/0xkaitou/oma-use.git}"
BIN_DIR="${OMA_USE_BIN_DIR:-$HOME/.local/bin}"
LIB_DIR="${OMA_USE_LIB_DIR:-$HOME/.local/lib/oma-use}"
SKILL_DIR="${OMA_USE_SKILL_DIR:-$HOME/.agents/skills/oma-use}"

SRC_DIR=""
TMP_CLONE=""
cleanup() {
  if [[ -n $TMP_CLONE && -d $TMP_CLONE ]]; then
    rm -rf "$TMP_CLONE"
  fi
}
trap cleanup EXIT

if [[ -n ${BASH_SOURCE[0]:-} && -f "$(dirname -- "${BASH_SOURCE[0]}")/bin/oma-use" ]]; then
  SRC_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
else
  command -v git >/dev/null 2>&1 || { echo "oma-use install: git is required" >&2; exit 1; }
  TMP_CLONE=$(mktemp -d)
  git clone --depth 1 "$REPO_URL" "$TMP_CLONE"
  SRC_DIR="$TMP_CLONE"
fi

mkdir -p "$BIN_DIR" "$LIB_DIR" "$SKILL_DIR"

install -m 0755 "$SRC_DIR/bin/oma-use" "$BIN_DIR/oma-use"
install -m 0755 "$SRC_DIR/bin/oma-use-bg" "$BIN_DIR/oma-use-bg"
for f in "$SRC_DIR"/bin/omarchy-hyprland-window-*; do
  install -m 0755 "$f" "$BIN_DIR/$(basename "$f")"
done
install -m 0644 "$SRC_DIR/lib/oma-use-hypr.sh" "$LIB_DIR/oma-use-hypr.sh"
install -m 0755 "$SRC_DIR/lib/oma-use-bg-pointer.py" "$LIB_DIR/oma-use-bg-pointer.py"
install -m 0755 "$SRC_DIR/lib/oma-use-a11y.py" "$LIB_DIR/oma-use-a11y.py"
install -m 0644 "$SRC_DIR/skill/SKILL.md" "$SKILL_DIR/SKILL.md"

# Wire the agent skill into any installed coding-agent harness skill directories
linked=()
for harness_skills in \
  "$HOME/.claude/skills" \
  "$HOME/.codex/skills" \
  "$HOME/.gemini/config/skills" \
  "$HOME/.config/opencode/skills"; do
  if [[ -d $harness_skills ]]; then
    ln -sfn "$SKILL_DIR" "$harness_skills/oma-use"
    linked+=("$harness_skills/oma-use")
  fi
done

echo "Installed oma-use into $BIN_DIR"
echo "Installed agent skill into $SKILL_DIR"
if (( ${#linked[@]} > 0 )); then
  printf 'Linked skill into: %s\n' "${linked[*]}"
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo ""
    echo "Note: $BIN_DIR is not on your PATH. Add this to ~/.bashrc or ~/.zshrc:"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

if [[ $WITH_DEPS == true ]] && ! command -v sway >/dev/null 2>&1; then
  if command -v omarchy >/dev/null 2>&1; then
    echo ""
    echo "Installing sway for oma-use bg..."
    omarchy pkg add sway || true
  fi
fi

if [[ -x "$BIN_DIR/oma-use" ]]; then
  echo ""
  "$BIN_DIR/oma-use" doctor || true
  if ! command -v sway >/dev/null 2>&1; then
    echo ""
    echo "Tip: For the isolated hidden display (oma-use bg), install sway once:"
    echo "  omarchy pkg add sway"
  fi
fi
