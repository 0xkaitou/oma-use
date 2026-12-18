---
name: oma-use
description: >
  Fast, zero-dependency Computer Use CLI for Omarchy Linux (Hyprland + Wayland) with an isolated
  hidden background display (own cursor, own keyboard, own clipboard), instant screen/window/workspace
  seeing (`oma-use shot`), and 1-frame atomic tiling.
  Use whenever the user asks to look at their screen, monitor, workspace, or a specific window
  ("look at my screen", "look at workspace 3", "look at my X window", "what's on my other monitor"),
  inspect or rearrange desktop windows, run/test GUI apps without interrupting them, take screenshots,
  record the screen across turns, or discover Omarchy commands.
---

# Omarchy Computer Use (`oma-use`)

Use `oma-use` instead of guessing raw `hyprctl dispatch` syntax or touching the user's live seat when running background GUI work.

## Golden Rule: Background Work Stays Hidden (`oma-use bg`)

When launching/testing GUI apps, clicking, typing, or browsing in the background, use **`oma-use bg`** — it runs an isolated headless Wayland display with its **own Wayland socket, own cursor, own keyboard, own clipboard, own private D-Bus, and isolated Chromium profile**. The user's physical cursor, keyboard focus, and clipboard are NEVER touched.

```bash
oma-use bg [--session NAME] start [--size 1920x1080]   # parallel agents use distinct --session names!
oma-use bg sessions [--json]                           # list all active hidden desktop sessions
oma-use bg run --wait -- foot -e btop                  # Chromium/Brave get an isolated profile + AT-SPI2 automatically
oma-use bg windows [--json]
oma-use bg batch "swap 5 6" "resize 200 0 5" "layout splitv 6"   # 1-frame atomic tiling inside bg
oma-use bg split|move|swap|resize|float|fullscreen|layout ...

# Semantic in-window targeting, reading & waiting (zero pixel guessing, zero flaky sleeps):
oma-use bg tree [--window QUERY] [--all] [--json]
oma-use bg read [--window QUERY] [--ocr] [--json]                # dump visible text via AT-SPI2 (~40ms) or --ocr fallback
oma-use bg wait (--name Q | --title Q | --idle) [--timeout 10]   # wait deterministically for UI/title/frame settle
oma-use bg shot --som [--window QUERY] [--out FILE] [--json]     # numbered [1..N] boxes + ref table
oma-use bg shot --grid [200] [--out FILE]                        # pixel coordinate ruler overlay (PIL or magick)
oma-use bg click --ref 4 [--double]                              # click element [4] from tree/--som
oma-use bg click --name "Install" [--role button]                # find & click by accessible name
oma-use bg type --name "Search" --clear --enter "hyprland"       # focus field by name, clear, type, submit

# Direct coordinates, keyboard, clipboard & live PiP peek:
oma-use bg click 640 400 [--button right] [--double]
oma-use bg move 640 400                        # cursor move (or `move left <id>` for window move)
oma-use bg scroll 3 [640 400]                  # +down / -up
oma-use bg drag 200 300 700 300 [--steps 12]
oma-use bg type "hello"
oma-use bg key ctrl+l Return
oma-use bg clip set "text" && oma-use bg clip get
oma-use bg peek [start|stop|status] [--size 480x360]   # live floating corner PiP preview of bg
oma-use bg record start [--out FILE] && oma-use bg record stop --json
oma-use bg clean                               # close all bg windows
oma-use bg stop
```

For an already running Chromium tab, `oma-use bg browser-preview --cdp-port-file PATH --tab-url URL` mirrors the exact tab into the hidden display after the user approves Chromium's DevTools connection. Use `peek start` to show the mirror. This preview follows same-origin navigation and sends no input to the browser. Keep normal background launches on isolated profiles.

## Seeing the User's Screen, Workspace, or Window (Read-Only, Zero Disruption)

Use `oma-use shot` and read the returned PNG — it never steals focus, never touches the clipboard, and never switches workspaces:

- **Named app or content** ("look at my tweet", "my X window", "Discord", "Brave"): go straight to `oma-use shot --window "<query>"` (1 command, ~0.3s; ranks exact/word-boundary title & class matches across all monitors and workspaces).
- **Unnamed or multi-monitor** ("look at my screen", "what's on my other monitor"): run `oma-use state` (shows all visible monitors' windows with titles in ~25ms) or `oma-use windows` first so you don't blindly screenshot the chat terminal's focused monitor, then shoot the right `--window 0x...` or `--monitor NAME` once.

```bash
oma-use shot --window "X" --scale 1920         # match by title, class, initialTitle, command, or 0x... address
oma-use shot --window "Brave" --json           # returns {path, target, mode, workspace, width, height, bytes}
oma-use shot --monitor HDMI-A-2 --scale 1920   # specific monitor ("what's on my other monitor")
oma-use shot --workspace 3 --scale 1920        # workspace 3 (captures its monitor if visible; offscreen grim -T composite if hidden)
oma-use shot --scale 1920                      # focused monitor
oma-use shot --window "Discord" --peek         # opt-in fallback ONLY if hidden & offscreen capture fails (switches, captures, restores)
```

- Hidden windows/workspaces use non-intrusive Hyprland 0.57 `grim -T <stableId>` offscreen capture first so the user's view never moves.
- If a hidden window/workspace cannot be captured offscreen, `oma-use shot` refuses safely instead of capturing the wrong visible pixels — pass `--peek` only when the user explicitly wants you to briefly peek and restore.

## Live Desktop Control (Fast 2-Turn Workflow)

When the user asks to inspect or rearrange their **live** Hyprland workspace:

1. **Observe in 1 call (<120ms, includes exact `TREE` in `arrange` DSL — no screenshot needed unless reading visual content inside panes):**
   ```bash
   oma-use state                               # monitors, visible windows + --proc, live dwindle TREE, layout, recording, cursor
   ```
2. **Rearrange declaratively in 1 atomic frame (~20ms, zero dwindle tree algebra, auto-pulls windows from other workspaces, restores focus):**
   ```bash
   # `|` = columns, `/` = vertical stack, `( )` = grouping, `:weight` = relative size (e.g. `:2`)
   oma-use arrange --workspace 2 "0xA/0xB | 0xC | 0xD/0xE | 'Soma Messages'"
   oma-use arrange "0xA:2 | 0xB:1" --dry-run   # preview tree + exact hyprctl batch ops
   oma-use arrange --append-rest "0xA | 0xB"   # keep any unmentioned workspace windows in a trailing column
   ```
   For single tiny tweaks (one swap, resize, or split), `oma-use batch` is also available:
   ```bash
   oma-use batch "swap d 0x..." "resize 120 0 0x..." && oma-use windows --workspace active
   ```

## Full Live Command Reference

```bash
oma-use state [--workspace ID|visible|active|all] [--json]
oma-use windows [--workspace ID|visible|active|all] [--proc] [--json]
oma-use arrange [-w ID|active] [--append-rest] [--focus Q] [--no-restore] [--dry-run] [--json] "<SPEC>"
oma-use batch [--no-restore] "<op>" ...
oma-use window focus|split|move|swap|resize|float|fullscreen|close ...
oma-use workspace list|focus|layout|move-monitor ...
oma-use layout save|restore|list|show|auto [on|off|status]   # save/restore exact dwindle layouts & toggle once-per-boot auto-restore
oma-use shot [--monitor NAME|--workspace ID|NAME|--window ADDR|QUERY|--match Q|--region X,Y,W,H] [--peek] [--grid [200]] [--scale 1920] [--out FILE] [--json]
oma-use record start [--monitor NAME] [--out FILE] [--audio] [--mic] [--json]
oma-use record status [--json] && oma-use record stop [--json]
oma-use launch [--url|--tui|--app] [--wait] [--timeout 10] [--json] <target>
oma-use click <x> <y> [--button right] [--double]  # zero-root Wayland virtual pointer (only when user asks)
oma-use scroll <notches> [x y]
oma-use drag <x1> <y1> <x2> <y2> [--steps 12]
oma-use key <combo> [--window ADDR]            # send_key_state down/up (no stuck keys)
oma-use type [--window ADDR] <text>
oma-use find <query> [--json]                  # searches live `omarchy commands --json` + Hyprland Lua bindings
oma-use doctor [--json]
```

## Rules
- **Never use the user's live desktop or live browsers unless explicitly requested** — always run GUI apps, browser QA, and visual checks inside `oma-use bg` (which enforces an isolated hidden display and isolated browser profile so Chromium/Brave never leaks tabs via `SingletonSocket`), or mock openers in tests. Set `OMA_USE_NO_LIVE_LAUNCH=1` in agent environments to hard-block `oma-use launch` against the live desktop.
- **Never pop any visual preview, image viewer, or QA window over the user's live desktop** — including `omarchy agent look plugin/app/theme` (which flashes a floating window on live Hyprland even with `no_initial_focus`), `imv`, `mpv`, `omaview`, or browser previews. Do all visual inspection, app/UI review, and screenshot QA inside `oma-use bg` (or by reading PNG files directly without opening a window on the user's workspace).
- Never run `ydotool` or send clicks/typing to the user's live desktop unless explicitly asked — use `oma-use bg` for background GUI work.
- Never run raw `omarchy screenrecord` across multiple tool calls — use `oma-use record start` / `stop` (or `oma-use bg record`).
- Never read the user's live clipboard (`oma-use clip get`) unless explicitly asked.
- For any stock Omarchy command not listed here, run `oma-use find <keyword>` first.
