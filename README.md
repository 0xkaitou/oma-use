# oma-use

**Fast, zero-dependency Computer Use CLI + Agent Skill for [Omarchy](https://omarchy.org) Linux (Hyprland + Wayland).**

Pure Bash + `jq` + stock Omarchy/Wayland tools. No Python virtualenv, no Rust build, no root, no background daemon, and **zero MCP context-window bloat**. Works identically with Claude Code, Codex, Gemini/Antigravity, OpenCode, Pi, and plain shell scripts.

## Why

Coding agents on Omarchy lose minutes to four avoidable bottlenecks:
1. **Hyprland syntax churn:** Guessing legacy `hyprctl dispatch` strings on Hyprland 0.57+ Lua (`hl.dsp.*`) or probing configs across 6+ tool turns.
2. **Sequential window rearranges:** Running one `hyprctl` call per turn — bouncing focus across windows and burning minutes for a layout change.
3. **Ephemeral-shell screen recording:** `omarchy screenrecord` getting killed when a tool shell exits between turns.
4. **Command discovery:** Grepping `/usr/bin` to find the right `omarchy` command or binding.

On an 8-operation asymmetric tiling rearrange + exact restore (16 Hyprland ops total):

| Method | Wall time | Compositor frames | Focus theft |
|---|---:|---:|---|
| Individual `hyprctl dispatch` agent turns | **2m 17s** (16 turns) | 16+ animated steps | Focus jumps every step |
| **`oma-use batch`** | **~20ms** (`23ms` forward, `18ms` back) | **1 atomic frame** | **Zero** (restores focus automatically) |

## Quick Install (Zero Sudo)

```bash
curl -fsSL https://raw.githubusercontent.com/0xkaitou/oma-use/main/install.sh | bash
```

Or from a local clone:

```bash
git clone https://github.com/0xkaitou/oma-use.git
cd oma-use
./install.sh
```

This installs:
- `oma-use` and the standalone `omarchy-hyprland-window-*` helpers into `~/.local/bin/`
- `oma-use-hypr.sh` into `~/.local/lib/oma-use/`
- The agent skill into `~/.agents/skills/oma-use/SKILL.md` (and symlinks it into any existing `~/.claude/skills`, `~/.codex/skills`, `~/.gemini/config/skills`, or `~/.config/opencode/skills` directories)

Never modifies `/usr/share/omarchy`. Uninstall anytime with `./uninstall.sh`.

## Commands

### 1. Observe (`state`, `windows`, `shot`)
```bash
# 1-call (<40ms) desktop snapshot: monitors, workspace, windows + terminal foreground commands, layout, recording, cursor
oma-use state
oma-use state --json

# Window list sorted by (workspace, x, y), with * on the active window and --proc for terminal child commands
oma-use windows --workspace active --proc
oma-use windows --workspace active --proc --json

# Instant non-interactive Wayland screenshot via grim (no slurp picker, no editor, no clipboard touch)
oma-use shot                                   # focused monitor
oma-use shot --window 0x55a1b2c3d4e0           # exact window geometry
oma-use shot --monitor HDMI-A-1 --scale 1920   # downscaled for fast vision tokens
```

### 2. Atomic Tiling & Workspace Control (`batch`, `window`, `workspace`)
Every tiling command supports **Hyprland 0.57+ Lua (`hl.dsp.*`) with automatic legacy `hyprctl dispatch` fallback**, validates window addresses before dispatching, and restores your previous typing focus when targeting another window by address.

```bash
# Execute multiple splits, moves, swaps, and resizes in ONE atomic hyprctl --batch IPC call
oma-use batch \
  "swap l 0x55a1..." \
  "split 0x55a2..." \
  "move l 0x55a3..." \
  "resize 120 0 0x55a1..."

# Single-window operations
oma-use window focus left                      # or 0x55a1...
oma-use window split 0x55a1...
oma-use window move left 0x55a1...             # or workspace:2 0x55a1... --silent
oma-use window swap down 0x55a1...
oma-use window resize -100 50 0x55a1...
oma-use window float toggle 0x55a1...
oma-use window fullscreen maximize 0x55a1...
oma-use window close 0x55a1...

# Workspace control
oma-use workspace list
oma-use workspace focus 3                      # or next | prev | previous
oma-use workspace layout dwindle               # current | dwindle | floating | scrolling | toggle
oma-use workspace move-monitor r
```

### 3. Persistent Screen Recording (`record`)
Runs inside a detached `systemd --user` transient unit so recordings survive across ephemeral agent tool calls, cleanly finalizes the MP4, and reports path + resolution/fps/duration:

```bash
oma-use record start                           # focused monitor via omarchy screenrecord
oma-use record start --monitor HDMI-A-2 --out ~/Videos/demo.mp4
oma-use record status --json
oma-use record stop --json                     # stops, waits for MP4 flush, prints path + metadata
```

### 4. Launch, Input & Live Omarchy Discovery (`launch`, `key`, `type`, `find`, `doctor`)
```bash
# Launch app/URL/TUI and wait for the new Hyprland window address
oma-use launch --url https://omarchy.org --wait --json
oma-use launch --tui btop --wait

# Native Wayland keystrokes & shortcuts (uses Hyprland send_key_state down/up — no stuck keys)
oma-use key ctrl+r --window 0x55a1...
oma-use type --window 0x55a1... "hello world"
oma-use cursor pos
oma-use cursor move 1200 700

# Search live installed `omarchy commands --json` + default Hyprland Lua bindings (never stale)
oma-use find screenrecord
oma-use find split --json

# Verify dependencies and Hyprland Lua mode
oma-use doctor
```

## Upstream Compatibility

Every `bin/omarchy-hyprland-window-*` helper follows Omarchy's native `# omarchy:summary=` / `# omarchy:args=` / `# omarchy:examples=` metadata format and passes `omarchy commands --check`, so they can also be dropped straight into `omacom/omarchy`.

## Testing

```bash
./test/run.sh
```

## License

[MIT](LICENSE)
