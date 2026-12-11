#!/bin/bash
# Shared Hyprland IPC helpers for oma-use (supports Hyprland 0.57+ Lua hl.dsp.* and legacy dispatchers).

oma_hypr_batch() {
  local joined="" cmd out line total=0 ok_count=0
  for cmd in "$@"; do
    joined+="${joined:+ ; }dispatch $cmd"
  done
  out=$(hyprctl --batch "$joined" 2>/dev/null) || return 1
  while IFS= read -r line; do
    [[ -n $line ]] || continue
    (( ++total ))
    [[ $line == "ok" ]] && (( ++ok_count ))
  done <<<"$out"
  if (( total == $# && ok_count == $# )); then
    return 0
  elif (( ok_count == 0 )); then
    return 1
  fi
  return 2
}

oma_hypr_dispatch() {
  local lua="$1"
  shift
  hyprctl dispatch "$lua" >/dev/null 2>&1 || hyprctl dispatch "$@" >/dev/null
}

oma_hypr_exec_batch() {
  # Args: count of lua cmds, followed by lua cmds, followed by legacy cmds
  local n="$1"
  shift
  local lua_cmds=("${@:1:n}")
  local legacy_cmds=("${@:n+1}")
  local status=0
  oma_hypr_batch "${lua_cmds[@]}" || status=$?
  if (( status == 1 )); then
    oma_hypr_batch "${legacy_cmds[@]}"
  elif (( status != 0 )); then
    return 1
  fi
}

oma_norm_dir() {
  case "$1" in
    l|left)  printf 'l' ;;
    r|right) printf 'r' ;;
    u|up)    printf 'u' ;;
    d|down)  printf 'd' ;;
    *)       return 1 ;;
  esac
}

oma_validate_addr() {
  local raw="$1"
  local addr="${raw#address:}"
  if [[ ! $addr =~ ^0x[0-9a-fA-F]+$ ]]; then
    echo "Invalid window address: $raw" >&2
    return 1
  fi
  if ! hyprctl clients -j | jq -e --arg a "$addr" 'any(.[]; .address == $a)' >/dev/null; then
    echo "Window not found: $addr" >&2
    return 1
  fi
  printf '%s' "$addr"
}
