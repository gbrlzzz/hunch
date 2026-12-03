#!/bin/sh
# Launcher: runs a Hunch script with the first Python >= 3.11 found.
# Usage: pyrun.sh <hook|cli> <script.py> [args...]
set -u
mode="${1:-cli}"
script="${2:-}"
[ $# -ge 2 ] && shift 2 || shift $#

MSG='Hunch needs Python 3.11+ (install e.g. `brew install python@3.12` or set HUNCH_PYTHON to a newer interpreter); Hunch is inactive until then.'
NAMES="python3.13 python3.12 python3.11 python3.14 python3.15 python3"

ok_py() {
  [ -n "$1" ] && "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
}

find_py() {
  if [ -n "${HUNCH_PYTHON:-}" ] && ok_py "$HUNCH_PYTHON"; then
    printf '%s\n' "$HUNCH_PYTHON"; return 0
  fi
  for n in $NAMES; do
    p=$(command -v "$n" 2>/dev/null) || continue
    if ok_py "$p"; then printf '%s\n' "$p"; return 0; fi
  done
  [ -n "${HUNCH_PYRUN_NO_FALLBACK:-}" ] && return 1  # test hook: skip the fixed fallback directories
  for d in /opt/homebrew/bin /usr/local/bin "$HOME/.local/bin" "$HOME/.pyenv/shims"; do
    for n in $NAMES; do
      if [ -x "$d/$n" ] && ok_py "$d/$n"; then printf '%s\n' "$d/$n"; return 0; fi
    done
  done
  return 1
}

py=$(find_py) && exec "$py" -I "$script" "$@"

if [ "$mode" = "hook" ]; then
  input=$(cat)
  printf '%s' "$input" | grep -Eq '"hook_event_name": *"UserPromptSubmit"' || exit 0
  dir="${CLAUDE_PLUGIN_DATA:-$HOME/.claude/plugins/data/hunch-hunch-research}"
  marker="$dir/.python-warned"
  if [ ! -e "$marker" ] || [ -n "$(find "$marker" -mmin +1440 2>/dev/null)" ]; then
    printf '{"systemMessage": "%s"}\n' "$MSG"
    mkdir -p "$dir" 2>/dev/null && touch "$marker" 2>/dev/null
  fi
  exit 0
fi

printf '%s\n' "$MSG" >&2
exit 3
