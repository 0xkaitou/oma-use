---
name: oma-use
description: >
  Fast, zero-dependency Computer Use CLI for Omarchy Linux (Hyprland + Wayland). Use whenever the user
  asks to inspect the desktop, rearrange/tile/split/move/swap/resize windows, switch workspaces, take a
  screenshot, record the screen across turns, launch apps and grab their window address, send keys/text,
  or discover Omarchy commands and Hyprland bindings.
---

# Omarchy Computer Use (`oma-use`)

Use `oma-use` instead of guessing raw `hyprctl dispatch` syntax or hunting through `/usr/bin/omarchy-*`. It uses stock Omarchy/Wayland tools, handles Hyprland 0.57+ Lua (`hl.dsp.*`) and legacy syntax automatically, executes multi-window rearranges in a single compositor frame (~20ms), and keeps screen recordings alive across agent turns via `systemd-run --user`.

## Fast 2-Turn Workflow

1. **Observe in 1 call (<40ms, no screenshot needed unless reading visual content inside panes):**
   ```bash
   oma-use state                         # monitors, active workspace, windows + --proc, layout, recording, cursor
   oma-use windows --workspace active --proc
   ```
2. **Act atomically and verify in 1 call:**
   ```bash
   oma-use batch "split 0x..." "move l 0x..." "swap d 0x..." && oma-use windows --workspace active
   ```

## Command Reference

```bash
# Desktop observation
oma-use state [--workspace ID|active] [--json]
oma-use windows [--workspace ID|active] [--proc] [--json]
oma-use shot [--monitor NAME|--window ADDR|--region X,Y,W,H] [--scale 1920] [--out FILE] [--json]

# Atomic tiling & window control (restores user focus automatically when targeting by address)
oma-use batch [--no-restore] "split 0x..." "move l 0x..." "swap d 0x..." "resize 120 0 0x..."
oma-use window focus <address|l|r|u|d|left|right|up|down>
oma-use window split|move|swap|resize|float|fullscreen|close ...
oma-use workspace list|focus|layout|move-monitor ...

# Persistent screen recording (survives ephemeral tool shells!)
oma-use record start [--monitor NAME] [--out FILE] [--audio] [--mic] [--json]
oma-use record status [--json]
oma-use record stop [--json]            # finalizes MP4 and prints path + dimensions/duration

# App launch + wait for window address
oma-use launch [--url|--tui|--app] [--wait] [--timeout 10] [--json] <target>

# Wayland input & live Omarchy discovery
oma-use key <combo> [--window ADDR]     # e.g. ctrl+r, alt+t, Return (uses send_key_state down/up)
oma-use type [--window ADDR] <text>     # wtype
oma-use cursor [pos | move X Y]
oma-use find <query> [--json]           # searches live `omarchy commands --json` + default Hyprland Lua bindings
oma-use doctor [--json]
```

## Rules
- Never run raw `omarchy screenrecord` across multiple tool calls (the ephemeral tool shell can kill the recorder on exit) — use `oma-use record start` / `oma-use record stop`.
- Never read the user's clipboard (`oma-use clip get`) unless they explicitly ask.
- For any Omarchy command not listed above, run `oma-use find <keyword>` first instead of guessing.
