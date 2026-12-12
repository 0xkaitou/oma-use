#!/usr/bin/env bash
# Automated test suite for oma-use (runs cleanly offline & in CI with mocked Wayland/Hyprland tools)

set -euo pipefail

# Isolate mocked CLI tests from caller-level agent live-display guard variables and live display sockets
unset OMA_USE_NO_LIVE_LAUNCH OMA_ALLOW_LIVE_DISPLAY WAYLAND_DISPLAY DISPLAY HYPRLAND_INSTANCE_SIGNATURE

REPO_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

PASS=0
assert_eq() {
  local label="$1" actual="$2" expected="$3"
  if [[ $actual != "$expected" ]]; then
    echo "FAIL [$label]: expected '$expected', got '$actual'" >&2
    exit 1
  fi
  (( ++PASS ))
}
assert_contains() {
  local label="$1" hay="$2" needle="$3"
  if [[ $hay != *"$needle"* ]]; then
    echo "FAIL [$label]: expected output to contain '$needle'" >&2
    echo "Output was: $hay" >&2
    exit 1
  fi
  (( ++PASS ))
}

echo "=== 1. Syntax check (bash -n & py_compile) ==="
bash -n "$REPO_DIR"/bin/oma-use "$REPO_DIR"/bin/oma-use-bg "$REPO_DIR"/bin/omarchy-hyprland-window-* \
  "$REPO_DIR"/lib/oma-use-hypr.sh "$REPO_DIR"/install.sh "$REPO_DIR"/uninstall.sh "$REPO_DIR"/test/run.sh
python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$REPO_DIR"/lib/oma-use-bg-pointer.py
(( ++PASS ))

echo "=== 2. Build mock Wayland/Hyprland/Omarchy toolchain ==="
MOCK="$TMP/mockbin"
mkdir -p "$MOCK" "$TMP/omarchy/default/hypr/bindings"

cat >"$TMP/omarchy/default/hypr/bindings/tiling.lua" <<'LUA'
o.bind("SUPER + J", "Toggle window split", hl.dsp.layout("togglesplit"))
o.bind("SUPER + SHIFT + LEFT", "Swap window left", hl.dsp.window.swap({ direction = "l" }))
LUA

cat >"$MOCK/hyprctl" <<'MOCK'
#!/bin/bash
LOG="${MOCK_LOG:?}"
MODE="${MOCK_MODE:-lua}"
case "$1" in
  version)
    echo "Hyprland 0.57.2"
    exit 0 ;;
  eval)
    [[ $MODE == "lua" ]] && { echo "ok"; exit 0; } || exit 1 ;;
  monitors)
    echo '[{"name":"HDMI-A-1","width":3440,"height":1440,"scale":1.0,"focused":true,"activeWorkspace":{"id":3}}]'
    exit 0 ;;
  activeworkspace)
    echo '{"id":3,"name":"3","monitor":"HDMI-A-1","windows":3}'
    exit 0 ;;
  workspaces)
    echo '[{"id":1,"name":"1","monitor":"HDMI-A-1","windows":1},{"id":3,"name":"3","monitor":"HDMI-A-1","windows":3}]'
    exit 0 ;;
  activewindow)
    echo '{"address":"0x3333"}'
    exit 0 ;;
  cursorpos)
    echo '{"x":1200,"y":640}'
    exit 0 ;;
  getoption)
    echo '{"str":"dwindle","set":true}'
    exit 0 ;;
  clients)
    if [[ -f ${MOCK_EXTRA_CLIENT:-/nonexistent} ]]; then
      cat <<'JSON'
[
  {"address":"0x1111","workspace":{"id":3,"name":"3"},"monitor":0,"at":[0,0],"size":[800,1400],"class":"brave","title":"Browser","floating":false,"pinned":false,"fullscreen":0,"pid":10},
  {"address":"0x2222","workspace":{"id":3,"name":"3"},"monitor":0,"at":[800,0],"size":[800,700],"class":"foot","title":"Term 1","floating":false,"pinned":false,"fullscreen":0,"pid":11},
  {"address":"0x3333","workspace":{"id":3,"name":"3"},"monitor":0,"at":[800,700],"size":[800,700],"class":"foot","title":"Term 2","floating":false,"pinned":false,"fullscreen":0,"pid":12},
  {"address":"0x4444","workspace":{"id":3,"name":"3"},"monitor":0,"at":[1600,0],"size":[800,1400],"class":"btop","title":"btop","floating":false,"pinned":false,"fullscreen":0,"pid":13}
]
JSON
    else
      cat <<'JSON'
[
  {"address":"0x1111","workspace":{"id":3,"name":"3"},"monitor":0,"at":[0,0],"size":[800,1400],"class":"brave","title":"Browser","floating":false,"pinned":false,"fullscreen":0,"pid":10},
  {"address":"0x2222","workspace":{"id":3,"name":"3"},"monitor":0,"at":[800,0],"size":[800,700],"class":"foot","title":"Term 1","floating":false,"pinned":false,"fullscreen":0,"pid":11},
  {"address":"0x3333","workspace":{"id":3,"name":"3"},"monitor":0,"at":[800,700],"size":[800,700],"class":"foot","title":"Term 2","floating":false,"pinned":false,"fullscreen":0,"pid":12}
]
JSON
    fi
    exit 0 ;;
  dispatch)
    shift
    if [[ $MODE == "legacy" && $1 == hl.dsp.* ]]; then
      exit 1
    fi
    printf 'dispatch %s\n' "$*" >>"$LOG"
    if [[ $* == *exec* && -n ${MOCK_EXTRA_CLIENT:-} ]]; then
      touch "$MOCK_EXTRA_CLIENT"
    fi
    echo "ok"
    exit 0 ;;
  --batch)
    payload="$2"
    if [[ $MODE == "legacy" && $payload == *hl.dsp.* ]]; then
      echo "lua not supported"
      exit 0
    fi
    printf 'batch %s\n' "$payload" >>"$LOG"
    n=$(awk -F' ; ' '{print NF}' <<<"$payload")
    for (( i=0; i<n; i++ )); do echo "ok"; done
    exit 0 ;;
esac
exit 1
MOCK

cat >"$MOCK/grim" <<'MOCK'
#!/bin/bash
printf 'grim %s\n' "$*" >>"${MOCK_LOG:?}"
out="${@: -1}"
printf '\x89PNG\r\n\x1a\nMOCKPNG' >"$out"
MOCK

cat >"$MOCK/wtype" <<'MOCK'
#!/bin/bash
printf 'wtype %s\n' "$*" >>"${MOCK_LOG:?}"
MOCK

cat >"$MOCK/wl-copy" <<'MOCK'
#!/bin/bash
cat >"${MOCK_CLIP:?}"
MOCK

cat >"$MOCK/wl-paste" <<'MOCK'
#!/bin/bash
cat "${MOCK_CLIP:?}"
MOCK

cat >"$MOCK/omarchy" <<'MOCK'
#!/bin/bash
if [[ $1 == "commands" && $2 == "--json" ]]; then
  echo '{"commands":[{"route":"omarchy capture screenrecording","summary":"Start or stop screen recording","args":"[--fullscreen]","aliases":["omarchy screenrecord"]},{"route":"omarchy theme set","summary":"Apply a theme","args":"<name>","aliases":[]}]}'
  exit 0
elif [[ $1 == "capture" && $2 == "screenrecording" && $3 == "--status" ]]; then
  exit 1
fi
exit 0
MOCK

chmod +x "$MOCK"/*

export PATH="$MOCK:$REPO_DIR/bin:/usr/bin:/bin"
export OMARCHY_PATH="$TMP/omarchy"
export MOCK_CLIP="$TMP/clip.txt"
export MOCK_EXTRA_CLIENT="$TMP/extra-client.flag"

echo "=== 3. Test Lua mode across all commands ==="
export MOCK_LOG="$TMP/lua.log"
export MOCK_MODE="lua"
: >"$MOCK_LOG"

state_json=$(oma-use state --json)
assert_eq "state.layout" "$(jq -r '.layout' <<<"$state_json")" "dwindle"
assert_eq "state.windows.len" "$(jq '.windows | length' <<<"$state_json")" "3"
assert_eq "state.cursor.x" "$(jq '.cursor.x' <<<"$state_json")" "1200"

ws_json=$(oma-use workspace list --json)
assert_eq "ws.len" "$(jq 'length' <<<"$ws_json")" "2"

oma-use workspace focus next
oma-use window float on 0x2222
oma-use window fullscreen maximize 0x2222
oma-use window close 0x2222
oma-use window split 0x2222
oma-use window move left 0x2222
oma-use window swap down 0x2222
oma-use window resize -100 +50 0x2222
oma-use batch "split 0x1111" "split 0x2222" "swap r 0x2222" "resize 120 0 0x1111"

# Error guard: bad address in batch must emit zero dispatches
before=$(wc -l <"$MOCK_LOG")
if oma-use batch "split 0x1111" "move l 0x9999" 2>/dev/null; then echo "FAIL: bad batch succeeded" >&2; exit 1; fi
if oma-use window split 0x9999 2>/dev/null; then echo "FAIL: bad split succeeded" >&2; exit 1; fi
if oma-use window resize bad 10 2>/dev/null; then echo "FAIL: bad resize succeeded" >&2; exit 1; fi
after=$(wc -l <"$MOCK_LOG")
assert_eq "error-guard-no-dispatch" "$after" "$before"

# Shot (monitor, window, region)
shot_path=$(oma-use shot --window 0x2222 --out "$TMP/win.png")
assert_eq "shot.path" "$shot_path" "$TMP/win.png"
[[ -s "$TMP/win.png" ]] || { echo "FAIL: shot file missing" >&2; exit 1; }
assert_contains "shot.geom" "$(cat "$MOCK_LOG")" "grim -g 800,0 800x700 $TMP/win.png"

# Launch + --wait
rm -f "$MOCK_EXTRA_CLIENT"
launched=$(oma-use launch --wait --timeout 2 --json "btop")
assert_eq "launch.addr" "$(jq -r '.address' <<<"$launched")" "0x4444"
rm -f "$MOCK_EXTRA_CLIENT"

# Key + Type + Cursor + Clip
oma-use key ctrl+r --window 0x1111
oma-use type --window 0x2222 "hello omarchy"
assert_eq "cursor.pos" "$(oma-use cursor pos)" "1200,640"
oma-use cursor move 500 400
oma-use clip set "oma-use-clip"
assert_eq "clip.roundtrip" "$(oma-use clip get)" "oma-use-clip"

# Find (live commands + bindings)
find_json=$(oma-use find screenrecord --json)
assert_eq "find.commands" "$(jq '.commands | length' <<<"$find_json")" "1"
find_bind=$(oma-use find togglesplit --json)
assert_eq "find.bindings" "$(jq '.bindings | length' <<<"$find_bind")" "1"

# Doctor
doc_json=$(oma-use doctor --json)
assert_eq "doctor.lua" "$(jq -r '.hyprlandLua' <<<"$doc_json")" "true"

lua_log=$(cat "$MOCK_LOG")
assert_contains "lua.batch" "$lua_log" 'hl.dsp.layout("togglesplit")'
assert_contains "lua.key.down" "$lua_log" 'hl.dsp.send_key_state({ mods = "CTRL", key = "r", state = "down", window = "address:0x1111" })'
assert_contains "lua.key.up" "$lua_log" 'hl.dsp.send_key_state({ mods = "CTRL", key = "r", state = "up", window = "address:0x1111" })'
assert_contains "lua.wtype" "$lua_log" 'wtype -- hello omarchy'

echo "=== 4. Test Legacy Hyprland fallback mode ==="
export MOCK_LOG="$TMP/legacy.log"
export MOCK_MODE="legacy"
: >"$MOCK_LOG"

oma-use workspace focus 3
oma-use window split 0x2222
oma-use batch "split 0x1111" "move l 0x2222" "resize -50 25 0x1111"
oma-use window float off 0x2222
oma-use cursor move 100 200

leg_log=$(cat "$MOCK_LOG")
assert_contains "legacy.ws" "$leg_log" "dispatch workspace 3"
assert_contains "legacy.batch" "$leg_log" "batch dispatch focuswindow address:0x1111 ; dispatch layoutmsg togglesplit ; dispatch focuswindow address:0x2222 ; dispatch movewindow l ; dispatch focuswindow address:0x1111 ; dispatch resizeactive -50 25 ; dispatch focuswindow address:0x3333"
assert_contains "legacy.float" "$leg_log" "dispatch settiled address:0x2222"
assert_contains "legacy.cursor" "$leg_log" "dispatch movecursor 100 200"

echo "=== 5. Test install.sh & uninstall.sh in isolated HOME ==="
FAKE_HOME="$TMP/home"
FAKE_OMA_BIN="$TMP/fake-omarchy-bin"
FAKE_OMA_LOG="$TMP/fake-omarchy.log"
mkdir -p "$FAKE_HOME/.claude/skills" "$FAKE_HOME/.codex/skills" "$FAKE_OMA_BIN"
cat >"$FAKE_OMA_BIN/omarchy-shell" <<EOF
#!/usr/bin/env bash
printf 'omarchy-shell %s\n' "\$*" >>"$FAKE_OMA_LOG"
EOF
cat >"$FAKE_OMA_BIN/omarchy" <<EOF
#!/usr/bin/env bash
printf 'omarchy %s\n' "\$*" >>"$FAKE_OMA_LOG"
EOF
chmod +x "$FAKE_OMA_BIN/omarchy-shell" "$FAKE_OMA_BIN/omarchy"
HOME="$FAKE_HOME" XDG_CONFIG_HOME="$FAKE_HOME/.config" XDG_STATE_HOME="$FAKE_HOME/.local/state" \
  WAYLAND_DISPLAY="wayland-mock" PATH="$FAKE_OMA_BIN:$PATH" "$REPO_DIR/install.sh" >/dev/null
[[ -x "$FAKE_HOME/.local/bin/oma-use" ]] || { echo "FAIL: oma-use not installed" >&2; exit 1; }
[[ -x "$FAKE_HOME/.local/bin/oma-use-bg" ]] || { echo "FAIL: oma-use-bg not installed" >&2; exit 1; }
[[ -x "$FAKE_HOME/.local/bin/omarchy-hyprland-window-batch" ]] || { echo "FAIL: window-batch not installed" >&2; exit 1; }
[[ -r "$FAKE_HOME/.local/lib/oma-use/oma-use-hypr.sh" ]] || { echo "FAIL: lib not installed" >&2; exit 1; }
[[ -x "$FAKE_HOME/.local/lib/oma-use/oma-use-bg-pointer.py" ]] || { echo "FAIL: bg pointer helper not installed" >&2; exit 1; }
[[ -x "$FAKE_HOME/.local/lib/oma-use/oma-use-a11y.py" ]] || { echo "FAIL: a11y helper not installed" >&2; exit 1; }
[[ -x "$FAKE_HOME/.local/lib/oma-use/oma-use-layout.py" ]] || { echo "FAIL: layout helper not installed" >&2; exit 1; }
[[ -r "$FAKE_HOME/.agents/skills/oma-use/SKILL.md" ]] || { echo "FAIL: skill not installed" >&2; exit 1; }
[[ -r "$FAKE_HOME/.config/omarchy/plugins/0xkaitou.oma-use/manifest.json" ]] || { echo "FAIL: bar plugin not installed" >&2; exit 1; }
[[ -r "$FAKE_HOME/.config/omarchy/plugins/0xkaitou.oma-use/BarWidget.qml" ]] || { echo "FAIL: bar plugin QML missing" >&2; exit 1; }
[[ -r "$FAKE_HOME/.local/state/oma-use/bg/status.json" ]] || { echo "FAIL: status.json seed missing" >&2; exit 1; }
[[ -L "$FAKE_HOME/.claude/skills/oma-use" ]] || { echo "FAIL: claude skill link missing" >&2; exit 1; }
[[ -L "$FAKE_HOME/.codex/skills/oma-use" ]] || { echo "FAIL: codex skill link missing" >&2; exit 1; }
oma_inst_log=$(cat "$FAKE_OMA_LOG")
assert_contains "install.plugin.rescan" "$oma_inst_log" "omarchy-shell shell rescanPlugins"
assert_contains "install.plugin.enable" "$oma_inst_log" "omarchy plugin enable 0xkaitou.oma-use --section right"
HOME="$FAKE_HOME" "$FAKE_HOME/.local/bin/oma-use" version | grep -q '^oma-use '
(( ++PASS ))

# Test self-symlink guard when OMA_USE_SKILL_DIR already points into a harness skills dir
SELF_HOME="$TMP/self-home"
mkdir -p "$SELF_HOME/.claude/skills"
HOME="$SELF_HOME" XDG_CONFIG_HOME="$SELF_HOME/.config" XDG_STATE_HOME="$SELF_HOME/.local/state" \
  OMA_USE_SKILL_DIR="$SELF_HOME/.claude/skills/oma-use" "$REPO_DIR/install.sh" --no-plugin >/dev/null
[[ -d "$SELF_HOME/.claude/skills/oma-use" && ! -L "$SELF_HOME/.claude/skills/oma-use" && -r "$SELF_HOME/.claude/skills/oma-use/SKILL.md" ]] || {
  echo "FAIL: self-symlink guard failed" >&2; exit 1;
}
(( ++PASS ))

: >"$FAKE_OMA_LOG"
HOME="$FAKE_HOME" XDG_CONFIG_HOME="$FAKE_HOME/.config" XDG_STATE_HOME="$FAKE_HOME/.local/state" \
  WAYLAND_DISPLAY="wayland-mock" PATH="$FAKE_OMA_BIN:$PATH" "$REPO_DIR/uninstall.sh" >/dev/null
[[ ! -e "$FAKE_HOME/.local/bin/oma-use" ]] || { echo "FAIL: oma-use not removed" >&2; exit 1; }
[[ ! -e "$FAKE_HOME/.claude/skills/oma-use" ]] || { echo "FAIL: claude skill link not removed" >&2; exit 1; }
[[ ! -e "$FAKE_HOME/.config/omarchy/plugins/0xkaitou.oma-use" ]] || { echo "FAIL: bar plugin not removed" >&2; exit 1; }
oma_uninst_log=$(cat "$FAKE_OMA_LOG")
assert_contains "uninstall.plugin.disable" "$oma_uninst_log" "omarchy plugin disable 0xkaitou.oma-use"
assert_contains "uninstall.plugin.remove" "$oma_uninst_log" "omarchy bar remove 0xkaitou.oma-use"
assert_contains "uninstall.plugin.rescan" "$oma_uninst_log" "omarchy-shell shell rescanPlugins"
(( ++PASS ))

echo "=== 6. Test v0.2 a11y ref resolution & annotation helpers ==="
python3 -m py_compile "$REPO_DIR/lib/oma-use-a11y.py"
REFS_SAMPLE="$TMP/refs.json"
cat >"$REFS_SAMPLE" <<'JSON'
[
  {"ref": 1, "role": "link", "raw_role": "link", "name": "Manual", "cx": 200, "cy": 40, "box": [160, 24, 80, 32], "app": "Chromium"},
  {"ref": 2, "role": "button", "raw_role": "push button", "name": "Get Omarchy", "cx": 640, "cy": 500, "box": [540, 480, 200, 40], "app": "Chromium"}
]
JSON
res_ref=$(python3 "$REPO_DIR/lib/oma-use-a11y.py" resolve --refs-file "$REFS_SAMPLE" --ref 2)
assert_eq "a11y.resolve.ref" "$(jq -r '.name' <<<"$res_ref")" "Get Omarchy"
assert_eq "a11y.resolve.cx" "$(jq -r '.cx' <<<"$res_ref")" "640"
if python3 -c "import PIL" 2>/dev/null; then
  python3 -c "from PIL import Image; Image.new('RGB', (800, 600), (15, 20, 30)).save('$TMP/base.png')"
  python3 "$REPO_DIR/lib/oma-use-a11y.py" annotate --in "$TMP/base.png" --out "$TMP/ann.png" --grid 200 --refs-file "$REFS_SAMPLE" --backend pil
  [[ -s "$TMP/ann.png" ]] || { echo "FAIL: annotated png (pil) missing" >&2; exit 1; }
  (( ++PASS ))
  if command -v magick >/dev/null 2>&1; then
    python3 "$REPO_DIR/lib/oma-use-a11y.py" annotate --in "$TMP/base.png" --out "$TMP/ann-magick.png" --grid 200 --refs-file "$REFS_SAMPLE" --backend magick
    [[ -s "$TMP/ann-magick.png" ]] || { echo "FAIL: annotated png (magick) missing" >&2; exit 1; }
    (( ++PASS ))
  fi
fi

echo "=== 7. Test oma-use layout save/restore/auto & shutdown-storm guard ==="
python3 -m py_compile "$REPO_DIR/lib/oma-use-layout.py"
python3 -m unittest discover -s "$REPO_DIR/test" -p "test_*.py" -v
(( ++PASS ))

echo "=== 8. Test live-launch guard & bg browser SingletonSocket wrapper ==="
set +e
guard_err=$(OMA_USE_NO_LIVE_LAUNCH=1 "$REPO_DIR/bin/oma-use" launch --url https://example.com 2>&1)
guard_rc=$?
peek_err=$(OMA_USE_NO_LIVE_LAUNCH=1 "$REPO_DIR/bin/oma-use-bg" peek start 2>&1)
peek_rc=$?
set -e
assert_eq "launch.blocked.rc" "$guard_rc" "126"
grep -q "oma-use bg" <<<"$guard_err" || { echo "FAIL: expected oma-use bg hint in guard_err: $guard_err" >&2; exit 1; }
(( ++PASS ))
assert_eq "peek.blocked.rc" "$peek_rc" "126"
grep -q "OMA_USE_NO_LIVE_LAUNCH=1" <<<"$peek_err" || { echo "FAIL: expected guard hint in peek_err: $peek_err" >&2; exit 1; }
(( ++PASS ))

BG_WRAP_DIR="$TMP/bg-wrap"
mkdir -p "$BG_WRAP_DIR/real" "$BG_WRAP_DIR/state/bin"
cat >"$BG_WRAP_DIR/real/chromium" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@"
EOF
cat >"$BG_WRAP_DIR/real/brave" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@"
EOF
cat >"$BG_WRAP_DIR/real/firefox" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@"
EOF
chmod +x "$BG_WRAP_DIR/real/chromium" "$BG_WRAP_DIR/real/brave" "$BG_WRAP_DIR/real/firefox"
(
  export BG_STATE_DIR="$BG_WRAP_DIR/state"
  # shellcheck disable=SC1090
  source <(awk '/^bg_ensure_browser_shims\(\)/{f=1} f && /^cmd_run\(\)/{exit} f{print}' "$REPO_DIR/bin/oma-use-bg")
  bg_ensure_browser_shims
)
wrap_out1=$(HOME="$TMP/fakehome" OMA_USE_BG_STATE_DIR="$BG_WRAP_DIR/state" OMA_USE_BG_CHROME_PROFILE="$BG_WRAP_DIR/state/chromium-profile" \
  PATH="$BG_WRAP_DIR/state/bin:$BG_WRAP_DIR/real:$PATH" brave https://example.com)
grep -q -- "--user-data-dir=$BG_WRAP_DIR/state/chromium-profile" <<<"$wrap_out1" || { echo "FAIL: wrapper did not inject isolated profile: $wrap_out1" >&2; exit 1; }
grep -q -- "--force-renderer-accessibility" <<<"$wrap_out1" || { echo "FAIL: wrapper did not inject a11y flag: $wrap_out1" >&2; exit 1; }
wrap_out2=$(HOME="$TMP/fakehome" OMA_USE_BG_STATE_DIR="$BG_WRAP_DIR/state" OMA_USE_BG_CHROME_PROFILE="$BG_WRAP_DIR/state/chromium-profile" \
  PATH="$BG_WRAP_DIR/state/bin:$BG_WRAP_DIR/real:$PATH" brave "--user-data-dir=$TMP/fakehome/.config/BraveSoftware/Brave-Browser" https://example.com)
grep -q -- "--user-data-dir=$BG_WRAP_DIR/state/chromium-profile" <<<"$wrap_out2" || { echo "FAIL: wrapper did not rewrite live profile: $wrap_out2" >&2; exit 1; }
if grep -q "BraveSoftware" <<<"$wrap_out2"; then echo "FAIL: live profile leaked: $wrap_out2" >&2; exit 1; fi
wrap_ff=$(HOME="$TMP/fakehome" OMA_USE_BG_STATE_DIR="$BG_WRAP_DIR/state" \
  PATH="$BG_WRAP_DIR/state/bin:$BG_WRAP_DIR/real:$PATH" firefox --profile "$TMP/fakehome/.mozilla/firefox/default" https://example.com)
grep -q -- "--no-remote" <<<"$wrap_ff" || { echo "FAIL: firefox wrapper missing --no-remote: $wrap_ff" >&2; exit 1; }
grep -q -- "$BG_WRAP_DIR/state/firefox-profile" <<<"$wrap_ff" || { echo "FAIL: firefox wrapper did not rewrite live profile: $wrap_ff" >&2; exit 1; }
if grep -q ".mozilla/firefox" <<<"$wrap_ff"; then echo "FAIL: live firefox profile leaked: $wrap_ff" >&2; exit 1; fi
wrap_olb=$(HOME="$TMP/fakehome" OMA_USE_BG_STATE_DIR="$BG_WRAP_DIR/state" OMA_USE_BG_CHROME_PROFILE="$BG_WRAP_DIR/state/chromium-profile" \
  PATH="$BG_WRAP_DIR/state/bin:$BG_WRAP_DIR/real:/usr/bin:/bin" omarchy-launch-browser https://example.com)
grep -q -- "--user-data-dir=$BG_WRAP_DIR/state/chromium-profile" <<<"$wrap_olb" || { echo "FAIL: omarchy-launch-browser shim did not route to isolated bg browser: $wrap_olb" >&2; exit 1; }
set +e
PATH="$BG_WRAP_DIR/state/bin:$BG_WRAP_DIR/real:/usr/bin:/bin" omarchy-cmd-browser-handoff brave https://example.com
handoff_rc=$?
set -e
assert_eq "bg.handoff.disabled" "$handoff_rc" "1"
(( ++PASS ))

echo "ALL TESTS PASSED ($PASS assertions)"
