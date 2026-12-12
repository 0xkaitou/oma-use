#!/usr/bin/env python3
"""
oma-use-layout.py — Workspace & dwindle tiling layout save/restore + toggleable auto-restore
for Omarchy Linux (Hyprland 0.57+ Lua & legacy IPC, plus oma-use bg Sway support for E2E testing).

Zero third-party Python dependencies (pure stdlib). Never reads or stores secrets or env vars.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# ---------- Constants & paths ----------

TERMINAL_CLASSES = {
    "foot",
    "alacritty",
    "kitty",
    "com.mitchellh.ghostty",
    "ghostty",
    "wezterm",
    "org.wezfurlong.wezterm",
    "tui",
}

SHELL_COMMS = {"bash", "zsh", "fish", "sh", "dash", "nu", "elvish"}

BROWSER_CLASSES = {
    "brave-browser": "brave",
    "brave": "brave",
    "chromium": "chromium",
    "google-chrome": "google-chrome-stable",
    "firefox": "firefox",
}

CHROMIUM_PROFILE_ROOTS = {
    "brave": Path(".config") / "BraveSoftware" / "Brave-Browser",
    "chromium": Path(".config") / "chromium",
    "google-chrome-stable": Path(".config") / "google-chrome",
}

BROWSER_TITLE_SUFFIXES = (
    " - Brave",
    " - Chromium",
    " - Google Chrome",
    " — Brave",
    " — Chromium",
    " — Google Chrome",
)

SECRET_QUERY_KEY_RE = re.compile(
    r"^(access_token|refresh_token|id_token|token|api[_-]?key|apikey|key|secret|client_secret|auth|authorization|code|password|passwd|sig|signature|jwt|bearer|session[_-]?id|sessionid)$",
    re.I,
)

SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|auth|bearer|cookie|credential|private[_-]?key)",
    re.I,
)

LAYOUT_EVENTS = {
    "openwindow",
    "closewindow",
    "movewindow",
    "movewindowv2",
    "workspace",
    "workspacev2",
    "changefloatingmode",
    "fullscreen",
    "monitoradded",
    "monitorremoved",
    "moveintogroup",
    "moveoutofgroup",
}

DEFAULT_CONFIG = {
    "auto_save": False,
    "auto_restore": False,
    "debounce_sec": 2.0,
    "default_name": "last",
}


def config_path() -> Path:
    env = os.environ.get("OMA_USE_LAYOUT_CONFIG")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "oma-use" / "layout.json"


def layouts_dir() -> Path:
    env = os.environ.get("OMA_USE_LAYOUT_DIR")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(xdg) / "oma-use" / "layouts"


def resolve_app_state_dir(rule: dict[str, Any], home: Path | None = None) -> Path | None:
    env_var = rule.get("state_dir_env")
    if isinstance(env_var, str) and env_var:
        env_val = os.environ.get(env_var)
        if env_val:
            return Path(env_val).expanduser()
    raw = rule.get("state_dir")
    if isinstance(raw, str) and raw:
        if raw.startswith("~/"):
            return (home or Path.home()) / raw[2:]
        return Path(raw).expanduser()
    return None


def boot_marker_path() -> Path:
    env = os.environ.get("OMA_USE_LAYOUT_BOOT_MARKER")
    if env:
        return Path(env)
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(rt) / "oma-use-layout-restored"


def restore_lock_path() -> Path:
    env = os.environ.get("OMA_USE_LAYOUT_RESTORE_LOCK")
    if env:
        return Path(env)
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(rt) / "oma-use-layout-restoring"


def is_restore_in_progress(max_age_sec: float = 120.0) -> bool:
    p = restore_lock_path()
    if not p.is_file():
        return False
    try:
        return (time.time() - p.stat().st_mtime) < max_age_sec
    except OSError:
        return False


def systemd_user_dir() -> Path:
    env = os.environ.get("OMA_USE_SYSTEMD_USER_DIR")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "systemd" / "user"


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{time.time_ns()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_config() -> dict[str, Any]:
    p = config_path()
    cfg = dict(DEFAULT_CONFIG)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    atomic_write_json(config_path(), merged, mode=0o600)


def validate_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
        raise ValueError(f"invalid layout name {name!r} (use [A-Za-z0-9._-])")
    if name in (".", ".."):
        raise ValueError(f"invalid layout name {name!r}")
    return name


# ---------- Process inspection (zero secrets / zero env vars) ----------

def is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def sanitize_cmdline(args: list[str]) -> list[str]:
    safe: list[str] = []
    redact_next = False
    for a in args:
        if redact_next:
            safe.append("<REDACTED>")
            redact_next = False
        elif "=" in a and SECRET_KEY_RE.search(a.split("=", 1)[0]):
            safe.append(a.split("=", 1)[0] + "=<REDACTED>")
        elif a.startswith("-") and SECRET_KEY_RE.search(a):
            safe.append(a)
            redact_next = True
        else:
            safe.append(a)
    return safe


def read_app_pid_state(
    pid: int,
    state_dir: Path | None = None,
    pattern: str = "pid-{pid}.json",
    fields: list[str] | None = None,
    alive_fn=is_pid_alive,
) -> dict[str, Any] | None:
    if not state_dir or not alive_fn(pid):
        return None
    p = state_dir / pattern.format(pid=pid)
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if "pid" in raw and raw.get("pid") != pid:
            return None
        allowed = set(fields or []) | {"cwd", "updatedAt"}
        out: dict[str, Any] = {"pid": pid}
        for k in allowed:
            if k in raw and isinstance(raw[k], str) and raw[k]:
                if SECRET_KEY_RE.search(k):
                    continue
                out[k] = raw[k]
        return out
    except Exception:
        return None


def prune_stale_pid_states(
    state_dir: Path | None,
    pattern: str = "pid-{pid}.json",
    alive_fn=is_pid_alive,
) -> int:
    if not state_dir or not state_dir.is_dir():
        return 0
    rx = re.escape(pattern).replace(re.escape("{pid}"), r"(\d+)")
    compiled = re.compile(rf"^{rx}$")
    removed = 0
    for entry in state_dir.iterdir():
        m = compiled.match(entry.name)
        if not m:
            continue
        pid = int(m.group(1))
        if not alive_fn(pid):
            try:
                entry.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def scan_proc_table() -> tuple[dict[int, dict[str, Any]], dict[int, list[int]]]:
    proc_info: dict[int, dict[str, Any]] = {}
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return proc_info, children
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat.rfind(")")
            comm = stat[stat.find("(") + 1 : rparen]
            rest = stat[rparen + 2 :].split()
            ppid = int(rest[1])
            raw_cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
            args = [a.decode("utf-8", errors="replace") for a in raw_cmd.split(b"\x00") if a]
            try:
                cwd = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                cwd = None
            proc_info[pid] = {
                "pid": pid,
                "ppid": ppid,
                "comm": comm,
                "cmdline": sanitize_cmdline(args),
                "cwd": cwd,
            }
            children.setdefault(ppid, []).append(pid)
        except OSError:
            continue
    return proc_info, children


def build_proc_tree(
    pid: int,
    proc_info: dict[int, dict[str, Any]],
    children: dict[int, list[int]],
    max_depth: int = 8,
    depth: int = 0,
) -> dict[str, Any] | None:
    if depth > max_depth or pid not in proc_info:
        return None
    node = dict(proc_info[pid])
    if depth < max_depth:
        kids = []
        for cpid in sorted(children.get(pid, [])):
            t = build_proc_tree(cpid, proc_info, children, max_depth, depth + 1)
            if t:
                kids.append(t)
        if kids:
            node["children"] = kids
    return node


def walk_proc_tree(node: dict[str, Any] | None):
    if not node:
        return
    yield node
    for ch in node.get("children", []):
        yield from walk_proc_tree(ch)


# ---------- Desktop entry index for reliable app/PWA launching ----------

def build_desktop_index() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return (by_wm_class_lower, by_name_lower) mapping to parsed Exec argv."""
    by_wm: dict[str, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    dirs = [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    ]
    # Scan system first so user ~/.local/share/applications overrides it
    for d in reversed(dirs):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.desktop")):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            in_main = False
            name = wm_class = exec_line = ""
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("["):
                    in_main = s == "[Desktop Entry]"
                    continue
                if not in_main or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k == "Name" and not name:
                    name = v.strip()
                elif k == "StartupWMClass" and not wm_class:
                    wm_class = v.strip()
                elif k == "Exec" and not exec_line:
                    exec_line = v.strip()
            if not exec_line:
                continue
            try:
                argv = [a for a in shlex.split(exec_line) if not re.fullmatch(r"%[a-zA-Z]", a)]
            except ValueError:
                continue
            if not argv:
                continue
            if wm_class:
                by_wm[wm_class.lower()] = argv
            if name:
                by_name[name.lower()] = argv
            by_wm.setdefault(p.stem.lower(), argv)
    return by_wm, by_name


def parse_cmdline_flags(cmdline: list[str], flag_map: dict[str, list[str]]) -> dict[str, str]:
    """Extract {field: value} from argv given {field: [flag_aliases]}."""
    alias_to_field: dict[str, str] = {}
    for field, flags in flag_map.items():
        for fl in flags:
            if isinstance(fl, str) and fl:
                alias_to_field[fl] = field
    found: dict[str, str] = {}
    i = 0
    while i < len(cmdline):
        a = cmdline[i]
        if a in alias_to_field and i + 1 < len(cmdline) and not cmdline[i + 1].startswith("-"):
            found[alias_to_field[a]] = cmdline[i + 1]
            i += 2
            continue
        if "=" in a:
            k, v = a.split("=", 1)
            if k in alias_to_field and v:
                found[alias_to_field[k]] = v
        i += 1
    return found


def match_terminal_app_rule(node: dict[str, Any], rules: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a process node against user-configured terminal_apps rules."""
    cmd = node.get("cmdline") or []
    if not cmd:
        return None
    joined = " ".join(cmd)
    base = Path(cmd[0]).name
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("name"):
            continue
        for sub in rule.get("match_cmdline") or []:
            if isinstance(sub, str) and sub and sub in joined:
                return rule
        for bn in rule.get("match_basename") or []:
            if isinstance(bn, str) and bn and base == bn:
                return rule
    return None


def build_terminal_launch(
    term_class: str,
    cwd: str | None,
    inner_cmd: list[str] | None = None,
    shell_wrap: bool = False,
) -> list[str]:
    cls = term_class.lower()
    work_dir = cwd if cwd and cwd.startswith("/") and cwd != "/" else str(Path.home())
    if inner_cmd and shell_wrap:
        inner_str = " ".join(shlex.quote(x) for x in inner_cmd) + "; exec bash"
        exec_args = ["bash", "-lc", inner_str]
    elif inner_cmd:
        exec_args = list(inner_cmd)
    else:
        exec_args = None

    if "foot" in cls:
        base = ["foot", f"--working-directory={work_dir}"]
        return base + (["-e"] + exec_args if exec_args else [])
    if "alacritty" in cls:
        base = ["alacritty", "--working-directory", work_dir]
        return base + (["-e"] + exec_args if exec_args else [])
    if "kitty" in cls:
        base = ["kitty", "--directory", work_dir]
        return base + (exec_args if exec_args else [])
    if "ghostty" in cls:
        base = ["ghostty", f"--working-directory={work_dir}"]
        return base + (["-e"] + exec_args if exec_args else [])
    base = ["foot", f"--working-directory={work_dir}"]
    return base + (["-e"] + exec_args if exec_args else [])


def sanitize_url(url: str) -> str | None:
    """Keep only safe navigable URLs and strip obvious secret query parameters."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u:
        return None
    try:
        parsed = urllib.parse.urlsplit(u)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "file"):
        return None
    if scheme in ("http", "https") and not parsed.netloc:
        return None
    if parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        clean_pairs = [(k, v) for k, v in pairs if not SECRET_QUERY_KEY_RE.match(k)]
        new_query = urllib.parse.urlencode(clean_pairs, doseq=True)
        u = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))
    return u


def _align4(n: int) -> int:
    return (n + 3) & ~3


def parse_snss_session_file(path: Path) -> list[dict[str, Any]]:
    """
    Read-only parser for Chromium/Brave SNSS Sessions/Session_* files (v1 & v3).
    Returns open windows: [{"window_id", "type", "selected_index", "active_title", "tabs": [{"url", "title", "pinned"}]}].
    Never reads Cookies, Login Data, Web Data, or Local State.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if len(data) < 8 or data[:4] != b"SNSS":
        return []

    pos = 8
    windows: dict[int, dict[str, Any]] = {}
    tab_window: dict[int, int] = {}
    tab_index: dict[int, int] = {}
    tab_navs: dict[int, dict[int, tuple[str, str]]] = {}
    tab_sel_nav: dict[int, int] = {}
    tab_pinned: dict[int, bool] = {}

    while pos + 3 <= len(data):
        size = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        if size == 0 or pos + size > len(data):
            break
        cmd_id = data[pos]
        payload = data[pos + 1 : pos + size]
        pos += size

        if cmd_id == 0 and len(payload) >= 8:  # kCommandSetTabWindow
            wid, tid = struct.unpack_from("<ii", payload, 0)
            old_w = tab_window.get(tid)
            if old_w is not None and old_w in windows:
                windows[old_w]["tabs"].discard(tid)
            tab_window[tid] = wid
            windows.setdefault(wid, {"type": 0, "selected_index": 0, "tabs": set()})["tabs"].add(tid)
        elif cmd_id == 2 and len(payload) >= 8:  # kCommandSetTabIndexInWindow
            tid, idx = struct.unpack_from("<ii", payload, 0)
            tab_index[tid] = idx
        elif cmd_id == 6 and len(payload) >= 16:  # kCommandUpdateTabNavigation (Pickle)
            p = 4  # skip uint32 pickle payload size
            if p + 12 > len(payload):
                continue
            tid, nav_idx = struct.unpack_from("<ii", payload, p)
            p += 8
            url_len = struct.unpack_from("<I", payload, p)[0]
            p += 4
            if p + url_len > len(payload):
                continue
            url = payload[p : p + url_len].decode("utf-8", errors="replace")
            p += _align4(url_len)
            title = ""
            if p + 4 <= len(payload):
                t_chars = struct.unpack_from("<I", payload, p)[0]
                p += 4
                t_bytes = t_chars * 2
                if p + t_bytes <= len(payload):
                    title = payload[p : p + t_bytes].decode("utf-16le", errors="replace")
            tab_navs.setdefault(tid, {})[nav_idx] = (url, title)
        elif cmd_id == 7 and len(payload) >= 8:  # kCommandSetSelectedNavigationIndex
            tid, nav_idx = struct.unpack_from("<ii", payload, 0)
            tab_sel_nav[tid] = nav_idx
        elif cmd_id == 8 and len(payload) >= 8:  # kCommandSetSelectedTabInIndex
            wid, sel = struct.unpack_from("<ii", payload, 0)
            windows.setdefault(wid, {"type": 0, "selected_index": 0, "tabs": set()})["selected_index"] = sel
        elif cmd_id == 9 and len(payload) >= 8:  # kCommandSetWindowType
            wid, wtype = struct.unpack_from("<ii", payload, 0)
            windows.setdefault(wid, {"type": 0, "selected_index": 0, "tabs": set()})["type"] = wtype
        elif cmd_id == 12 and len(payload) >= 5:  # kCommandSetPinnedState
            tid = struct.unpack_from("<i", payload, 0)[0]
            tab_pinned[tid] = bool(payload[4])
        elif cmd_id == 16 and len(payload) >= 4:  # kCommandTabClosed
            tid = struct.unpack_from("<i", payload, 0)[0]
            w = tab_window.pop(tid, None)
            if w is not None and w in windows:
                windows[w]["tabs"].discard(tid)
            tab_index.pop(tid, None)
            tab_navs.pop(tid, None)
            tab_sel_nav.pop(tid, None)
            tab_pinned.pop(tid, None)
        elif cmd_id == 17 and len(payload) >= 4:  # kCommandWindowClosed
            wid = struct.unpack_from("<i", payload, 0)[0]
            wobj = windows.pop(wid, None)
            if wobj:
                for tid in list(wobj["tabs"]):
                    tab_window.pop(tid, None)
                    tab_index.pop(tid, None)
                    tab_navs.pop(tid, None)
                    tab_sel_nav.pop(tid, None)

    result: list[dict[str, Any]] = []
    for wid, wobj in sorted(windows.items()):
        tids = sorted(wobj["tabs"], key=lambda t: (tab_index.get(t, 10**9), t))
        tabs_out: list[dict[str, Any]] = []
        for tid in tids:
            navs = tab_navs.get(tid) or {}
            if not navs:
                continue
            sel = tab_sel_nav.get(tid)
            if sel not in navs:
                sel = max(navs.keys())
            raw_url, title = navs[sel]
            clean_url = sanitize_url(raw_url)
            tabs_out.append({
                "url": clean_url,
                "raw_scheme": urllib.parse.urlsplit(raw_url).scheme.lower() if raw_url else "",
                "title": title,
                "pinned": tab_pinned.get(tid, False),
            })
        if not tabs_out:
            continue
        sel_idx = wobj["selected_index"]
        if sel_idx < 0 or sel_idx >= len(tabs_out):
            sel_idx = 0
        urls = [t["url"] for t in tabs_out if t["url"]]
        result.append({
            "window_id": wid,
            "type": wobj["type"],
            "selected_index": sel_idx,
            "active_title": tabs_out[sel_idx]["title"],
            "titles": [t["title"] for t in tabs_out if t["title"]],
            "urls": urls,
        })
    return result


def parse_browser_profile_from_cmdline(exe: str, cmdline: list[str], home: Path | None = None) -> tuple[Path | None, str, bool]:
    """Return (user_data_dir, profile_dir_name, custom_user_data_dir) for a Chromium-family process."""
    # Chromium overwrites NUL bytes in /proc/<pid>/cmdline with spaces (single-element argv).
    tokens: list[str] = []
    for item in cmdline:
        if " --" in item:
            try:
                tokens.extend(shlex.split(item))
            except ValueError:
                tokens.extend(item.split())
        else:
            tokens.append(item)
    user_data_dir: Path | None = None
    profile_dir = "Default"
    custom_udd = False
    i = 0
    while i < len(tokens):
        a = tokens[i]
        if a.startswith("--user-data-dir="):
            user_data_dir = Path(a.split("=", 1)[1])
            custom_udd = True
        elif a == "--user-data-dir" and i + 1 < len(tokens):
            user_data_dir = Path(tokens[i + 1])
            custom_udd = True
            i += 1
        elif a.startswith("--profile-directory="):
            profile_dir = a.split("=", 1)[1] or "Default"
        elif a == "--profile-directory" and i + 1 < len(tokens):
            profile_dir = tokens[i + 1] or "Default"
            i += 1
        i += 1
    if user_data_dir is None:
        rel = CHROMIUM_PROFILE_ROOTS.get(exe)
        if rel is not None:
            user_data_dir = (home or Path.home()) / rel
    return user_data_dir, profile_dir, custom_udd


def normalize_browser_title(title: str) -> str:
    t = (title or "").strip()
    for suf in BROWSER_TITLE_SUFFIXES:
        if t.endswith(suf):
            t = t[: -len(suf)].strip()
            break
    # Strip leading unread count badges like "(1) " or "(834) "
    t = re.sub(r"^\(\d+\+?\)\s+", "", t).strip()
    return t.lower()


def load_chromium_session_windows(user_data_dir: Path | None, profile_dir: str = "Default") -> list[dict[str, Any]]:
    """Load normal (type==0) open browser windows from the newest Sessions/Session_* file."""
    if not user_data_dir:
        return []
    sess_dir = user_data_dir / profile_dir / "Sessions"
    if not sess_dir.is_dir():
        return []
    files = sorted(sess_dir.glob("Session_*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files[:3]:
        wins = [w for w in parse_snss_session_file(f) if w.get("type", 0) == 0]
        if wins:
            return wins
    return []


def match_browser_windows_to_snss(
    clients: list[dict[str, Any]],
    snss_windows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """
    Match Hyprland browser clients (same browser+profile) 1:1 to SNSS open windows.
    Strategy:
      1) Exact normalized active_title match
      2) Substring/prefix active_title match or exact match on any tab title
      3) Positional fallback among remaining unmatched windows
    Returns {client_address: snss_window_dict}.
    """
    if not clients or not snss_windows:
        return {}
    assigned: dict[str, dict[str, Any]] = {}
    used_snss: set[int] = set()

    norm_clients = [(str(c.get("address") or ""), normalize_browser_title(c.get("title") or "")) for c in clients]
    norm_snss = [
        (
            idx,
            normalize_browser_title(w.get("active_title") or ""),
            [normalize_browser_title(t) for t in (w.get("titles") or []) if t],
            w,
        )
        for idx, w in enumerate(snss_windows)
    ]

    # Pass 1: exact normalized active_title match
    for addr, ctitle in norm_clients:
        if not ctitle or addr in assigned:
            continue
        for idx, stitle, _, w in norm_snss:
            if idx in used_snss or not stitle:
                continue
            if ctitle == stitle:
                assigned[addr] = w
                used_snss.add(idx)
                break

    # Pass 2: prefix/substring on active_title OR exact match on any tab title
    for addr, ctitle in norm_clients:
        if not ctitle or addr in assigned:
            continue
        for idx, stitle, all_titles, w in norm_snss:
            if idx in used_snss:
                continue
            if (stitle and (ctitle in stitle or stitle in ctitle)) or (ctitle in all_titles):
                assigned[addr] = w
                used_snss.add(idx)
                break

    # Pass 3: positional fallback for remaining unmatched windows (e.g. SNSS flush lag on active title)
    remaining_snss = [w for idx, _, _, w in norm_snss if idx not in used_snss]
    rem_iter = iter(remaining_snss)
    for addr, _ in norm_clients:
        if addr in assigned:
            continue
        nxt = next(rem_iter, None)
        if nxt is not None:
            assigned[addr] = nxt

    return assigned


def resolve_launch_spec(
    client: dict[str, Any],
    proc_tree: dict[str, Any] | None,
    desktop_wm: dict[str, list[str]],
    desktop_name: dict[str, list[str]],
    pins: dict[str, dict[str, Any]] | None = None,
    terminal_apps: list[dict[str, Any]] | None = None,
    browser_session_match: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Determine a clean, secret-free launch specification for a captured window."""
    cls = client.get("class") or ""
    icls = client.get("initialClass") or cls
    title = client.get("title") or ""
    addr = client.get("address") or ""
    cls_l = cls.lower()
    icls_l = icls.lower()
    pins = pins or {}
    rules = terminal_apps or []

    # 1. Terminal / TUI windows
    if cls_l in TERMINAL_CLASSES or icls_l in TERMINAL_CLASSES:
        nodes = list(walk_proc_tree(proc_tree))
        # Check for user-configured terminal app rules (e.g. stateful TUI apps)
        if rules:
            for n in nodes:
                rule = match_terminal_app_rule(n, rules)
                if not rule:
                    continue
                app_pid = n["pid"]
                pin = pins.get(addr) or pins.get(str(app_pid)) or pins.get(str(client.get("pid", "")))
                arg_specs = [a for a in (rule.get("args") or []) if isinstance(a, dict) and a.get("field")]
                cwd_field = str(rule.get("cwd_field") or "cwd")
                fields = [str(a["field"]) for a in arg_specs]
                state_dir = resolve_app_state_dir(rule)
                state_pattern = str(rule.get("state_file_pattern") or "pid-{pid}.json")
                pid_st = read_app_pid_state(app_pid, state_dir=state_dir, pattern=state_pattern, fields=fields + [cwd_field])
                flag_map: dict[str, list[str]] = {}
                for a in arg_specs:
                    pf = a.get("parse_flags")
                    if isinstance(pf, list) and pf:
                        flag_map[str(a["field"])] = [str(x) for x in pf]
                    elif a.get("flag"):
                        flag_map[str(a["field"])] = [str(a["flag"])]
                cwd_flags = rule.get("cwd_flags")
                if isinstance(cwd_flags, list) and cwd_flags:
                    flag_map[cwd_field] = [str(x) for x in cwd_flags]
                parsed_args = parse_cmdline_flags(n.get("cmdline") or [], flag_map)
                cwd = (
                    (pin or {}).get(cwd_field)
                    or (pid_st or {}).get(cwd_field)
                    or parsed_args.get(cwd_field)
                    or n.get("cwd")
                    or str(Path.home())
                )
                raw_exec = str(rule.get("exec") or rule["name"])
                app_bin = str(Path.home() / raw_exec[2:]) if raw_exec.startswith("~/") else os.path.expanduser(raw_exec)
                if os.path.isabs(app_bin) and not os.path.exists(app_bin):
                    app_bin = str(rule.get("fallback_exec") or rule["name"])
                app_cmd = [app_bin]
                meta: dict[str, Any] = {"app": str(rule["name"]), "cwd": cwd}
                for a in arg_specs:
                    field = str(a["field"])
                    val = (pin or {}).get(field) or (pid_st or {}).get(field) or parsed_args.get(field)
                    if val:
                        flag = a.get("flag")
                        if isinstance(flag, str) and flag:
                            app_cmd += [flag, str(val)]
                        else:
                            app_cmd.append(str(val))
                        meta[field] = str(val)
                if pin and pin.get("title"):
                    meta["title"] = pin["title"]
                cmd = build_terminal_launch(
                    cls_l or "foot",
                    cwd,
                    app_cmd,
                    shell_wrap=bool(rule.get("shell_wrap", True)),
                )
                return {"kind": "terminal-app", "cmd": cmd, "cwd": cwd, "meta": meta}

        # Standard terminal: find deepest shell cwd & any foreground non-shell app
        shell_cwd = None
        fg_cmd = None
        for n in nodes[1:]:
            comm = (n.get("comm") or "").lower()
            if comm in SHELL_COMMS:
                if n.get("cwd"):
                    shell_cwd = n["cwd"]
            elif n.get("cmdline") and comm not in ("foot", "alacritty", "kitty", "ghostty"):
                fg_cmd = n["cmdline"]
                if n.get("cwd") and not shell_cwd:
                    shell_cwd = n["cwd"]
        cwd = shell_cwd or (proc_tree.get("cwd") if proc_tree else None) or str(Path.home())
        if cwd == "/":
            cwd = str(Path.home())
        cmd = build_terminal_launch(cls_l or "foot", cwd, fg_cmd, shell_wrap=bool(fg_cmd))
        return {"kind": "terminal", "cmd": cmd, "cwd": cwd, "meta": {"terminal": cls_l}}

    # 2. Multi-window browsers (Brave / Chromium / Chrome / Firefox)
    if cls_l in BROWSER_CLASSES:
        exe = BROWSER_CLASSES[cls_l]
        cmdline = (proc_tree or {}).get("cmdline") or []
        udd, prof, custom_udd = parse_browser_profile_from_cmdline(exe, cmdline)
        extra_flags: list[str] = []
        if custom_udd and udd is not None:
            extra_flags.extend([f"--user-data-dir={udd}", "--no-first-run", "--no-default-browser-check"])
        if prof and prof != "Default":
            extra_flags.append(f"--profile-directory={prof}")
        urls = list((browser_session_match or {}).get("urls") or [])
        cmd = [exe, *extra_flags, "--new-window", *urls]
        meta: dict[str, Any] = {"browser": exe, "profile": prof}
        if custom_udd and udd is not None:
            meta["userDataDir"] = str(udd)
        if urls:
            meta["urls"] = urls
            meta["tabCount"] = len(urls)
        spec: dict[str, Any] = {
            "kind": "browser",
            "cmd": cmd,
            "cwd": str(Path.home()),
            "meta": meta,
        }
        if not urls:
            spec["first_cmd"] = [exe, *extra_flags]
        return spec

    # 3. Desktop entries by StartupWMClass or Title (covers Discord, Slack, webapps, custom .desktop launchers, etc.)
    if cls_l in desktop_wm:
        return {"kind": "desktop", "cmd": desktop_wm[cls_l], "cwd": str(Path.home()), "meta": {"match": "wm_class"}}
    if icls_l in desktop_wm:
        return {"kind": "desktop", "cmd": desktop_wm[icls_l], "cwd": str(Path.home()), "meta": {"match": "initial_class"}}
    if title.lower() in desktop_name:
        return {"kind": "desktop", "cmd": desktop_name[title.lower()], "cwd": str(Path.home()), "meta": {"match": "title"}}

    # 4. Generic Chromium PWA class fallback: chrome-<host>__<path>-Default
    m = re.match(r"^chrome-([^-].*?)(?:-Default|-Profile_\d+)$", cls)
    if m:
        raw = m.group(1)
        if "__" in raw:
            host_part, path_part = raw.split("__", 1)
            url = f"https://{host_part}/{path_part.replace('_', '/')}"
        else:
            url = f"https://{raw}/"
        if shutil.which("omarchy-launch-webapp"):
            return {"kind": "webapp", "cmd": ["omarchy-launch-webapp", url], "cwd": str(Path.home()), "meta": {"url": url}}
        return {"kind": "webapp", "cmd": ["chromium", f"--app={url}"], "cwd": str(Path.home()), "meta": {"url": url}}

    # 5. Fallback: top-level sanitized process cmdline
    if proc_tree and proc_tree.get("cmdline"):
        cwd = proc_tree.get("cwd") or str(Path.home())
        return {"kind": "exec", "cmd": proc_tree["cmdline"], "cwd": cwd, "meta": {}}

    return {"kind": "unknown", "cmd": [], "cwd": str(Path.home()), "meta": {}}


# ---------- Dwindle binary split tree extraction ----------

def _rect(w: dict[str, Any]) -> tuple[int, int, int, int]:
    at = w.get("at") or [0, 0]
    sz = w.get("size") or [0, 0]
    x, y = int(at[0]), int(at[1])
    width, height = max(1, int(sz[0])), max(1, int(sz[1]))
    return x, y, x + width, y + height


def extract_dwindle_tree(windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    Reconstruct an exact binary guillotine split tree from tiled window bounding boxes.
    Each internal node is:
      {"type": "split", "dir": "h"|"v", "ratio": float, "first": node, "second": node}
    where dir="h" splits left|right (preselect r) and dir="v" splits top/bottom (preselect d).
    Each leaf is:
      {"type": "leaf", "window": win_dict}
    """
    if not windows:
        return None
    if len(windows) == 1:
        return {"type": "leaf", "window": windows[0]}

    rects = [_rect(w) for w in windows]
    min_x = min(r[0] for r in rects)
    min_y = min(r[1] for r in rects)
    max_x = max(r[2] for r in rects)
    max_y = max(r[3] for r in rects)
    total_w = max(1, max_x - min_x)
    total_h = max(1, max_y - min_y)

    tol = 4
    candidates: list[tuple[float, str, float, list[dict[str, Any]], list[dict[str, Any]]]] = []

    # Try vertical cuts (dir="h": left | right)
    by_x = sorted(zip(windows, rects), key=lambda pair: (pair[1][0], pair[1][1]))
    for i in range(1, len(by_x)):
        left_pairs = by_x[:i]
        right_pairs = by_x[i:]
        max_left_x2 = max(p[1][2] for p in left_pairs)
        min_right_x1 = min(p[1][0] for p in right_pairs)
        if max_left_x2 <= min_right_x1 + tol:
            cut_x = (max_left_x2 + min_right_x1) / 2.0
            ratio = max(0.05, min(0.95, (cut_x - min_x) / total_w))
            score = abs(ratio - 0.5)
            candidates.append((score, "h", round(ratio, 4), [p[0] for p in left_pairs], [p[0] for p in right_pairs]))

    # Try horizontal cuts (dir="v": top / bottom)
    by_y = sorted(zip(windows, rects), key=lambda pair: (pair[1][1], pair[1][0]))
    for i in range(1, len(by_y)):
        top_pairs = by_y[:i]
        bot_pairs = by_y[i:]
        max_top_y2 = max(p[1][3] for p in top_pairs)
        min_bot_y1 = min(p[1][1] for p in bot_pairs)
        if max_top_y2 <= min_bot_y1 + tol:
            cut_y = (max_top_y2 + min_bot_y1) / 2.0
            ratio = max(0.05, min(0.95, (cut_y - min_y) / total_h))
            score = abs(ratio - 0.5)
            candidates.append((score, "v", round(ratio, 4), [p[0] for p in top_pairs], [p[0] for p in bot_pairs]))

    if candidates:
        # Prefer the most balanced cut (closest to 0.50); tie-break preferring horizontal ("h") split
        candidates.sort(key=lambda c: (round(c[0], 3), 0 if c[1] == "h" else 1))
        _, split_dir, ratio, first_wins, second_wins = candidates[0]
        return {
            "type": "split",
            "dir": split_dir,
            "ratio": ratio,
            "first": extract_dwindle_tree(first_wins),
            "second": extract_dwindle_tree(second_wins),
        }

    # Rare non-guillotine fallback: split sorted reading order in half
    ordered = sorted(windows, key=lambda w: (_rect(w)[0], _rect(w)[1]))
    mid = len(ordered) // 2
    return {
        "type": "split",
        "dir": "h" if total_w >= total_h else "v",
        "ratio": 0.5,
        "first": extract_dwindle_tree(ordered[:mid]),
        "second": extract_dwindle_tree(ordered[mid:]),
    }


def first_leaf(node: dict[str, Any]) -> dict[str, Any]:
    cur = node
    while cur.get("type") == "split":
        cur = cur["first"]
    return cur["window"]


def iter_tree_leaves(node: dict[str, Any] | None):
    if not node:
        return
    if node.get("type") == "leaf":
        yield node["window"]
    elif node.get("type") == "split":
        yield from iter_tree_leaves(node.get("first"))
        yield from iter_tree_leaves(node.get("second"))


def count_snapshot_windows(snap: dict[str, Any] | None) -> int:
    if not snap or not isinstance(snap, dict):
        return 0
    total = 0
    for ws in snap.get("workspaces", []):
        total += len(list(iter_tree_leaves(ws.get("tree"))))
        total += len(ws.get("floating") or [])
    return total


# ---------- Critical Shutdown-Storm Guard ----------

def is_system_stopping() -> tuple[bool, str]:
    """Detect active systemd shutdown/reboot or Omarchy close-all teardown."""
    for cmd in (["systemctl", "is-system-running"], ["systemctl", "--user", "is-system-running"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=1.5)
            out = (r.stdout or "").strip().lower()
            if out == "stopping":
                return True, f"{' '.join(cmd)}==stopping"
        except Exception:
            pass
    # Scan /proc for omarchy-system reboot/shutdown/logout or omarchy-hyprland-window-close-all
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                raw = Path(f"/proc/{entry}/cmdline").read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            text = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore")
            if "omarchy-hyprland-window-close-all" in text:
                return True, "omarchy-hyprland-window-close-all"
            if "omarchy-system" in text and any(
                tok in text for tok in (" reboot", " shutdown", " logout", " firmware")
            ):
                return True, "omarchy-system"
    except OSError:
        pass
    return False, ""


class ShutdownGuard:
    """Protects valid saved snapshots from being clobbered by shutdown/mass-close storms."""

    def __init__(self, storm_window_sec: float = 2.5, drop_cooldown_sec: float = 4.5):
        self.storm_window_sec = storm_window_sec
        self.drop_cooldown_sec = drop_cooldown_sec
        self.close_times: list[float] = []

    def record_close(self, now: float | None = None) -> None:
        t = time.monotonic() if now is None else now
        self.close_times.append(t)
        cutoff = t - max(self.storm_window_sec, self.drop_cooldown_sec) - 1.0
        self.close_times = [x for x in self.close_times if x >= cutoff]

    def evaluate(
        self,
        live_count: int,
        saved_count: int,
        now: float | None = None,
        system_stopping: bool = False,
    ) -> tuple[bool, str]:
        t = time.monotonic() if now is None else now
        if system_stopping:
            return False, "system_stopping"
        if live_count <= 0 and saved_count > 0:
            return False, "empty_desktop_guard"
        recent_closes = [x for x in self.close_times if t - x <= self.storm_window_sec]
        if len(recent_closes) >= 2:
            return False, f"close_storm({len(recent_closes)}_in_{self.storm_window_sec}s)"
        cooldown_closes = [x for x in self.close_times if t - x <= self.drop_cooldown_sec]
        if saved_count >= 2 and live_count <= saved_count * 0.5 and cooldown_closes:
            return False, f"rapid_window_drop({saved_count}->{live_count})"
        return True, "ok"


# ---------- Hyprland IPC helpers ----------

class HyprBackend:
    def __init__(self) -> None:
        self._lua_mode: bool | None = None
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
            hdir = Path(rt) / "hypr"
            if hdir.is_dir():
                cands = sorted(hdir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
                for c in cands:
                    if (c / ".socket.sock").exists():
                        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = c.name
                        break

    def json_cmd(self, *args: str) -> Any:
        r = subprocess.run(["hyprctl", "-j", *args], capture_output=True, text=True, check=True)
        return json.loads(r.stdout)

    def get_option(self, opt: str) -> Any:
        r = subprocess.run(["hyprctl", "-j", "getoption", opt], capture_output=True, text=True)
        if r.returncode != 0:
            return None
        try:
            return json.loads(r.stdout)
        except Exception:
            return None

    def is_lua(self) -> bool:
        if self._lua_mode is None:
            r = subprocess.run(["hyprctl", "eval", "1"], capture_output=True, text=True)
            self._lua_mode = r.returncode == 0
        return self._lua_mode

    def dispatch(self, lua_cmd: str, legacy_cmd: str) -> bool:
        if self.is_lua():
            r = subprocess.run(["hyprctl", "dispatch", lua_cmd], capture_output=True, text=True)
            if r.returncode == 0 and "ok" in (r.stdout or "").lower():
                return True
        r = subprocess.run(["hyprctl", "dispatch", legacy_cmd], capture_output=True, text=True)
        return r.returncode == 0 and "ok" in (r.stdout or "").lower()

    def batch(self, pairs: list[tuple[str, str]]) -> bool:
        if not pairs:
            return True
        if self.is_lua():
            payload = " ; ".join(f"dispatch {lu}" for lu, _ in pairs)
            r = subprocess.run(["hyprctl", "--batch", payload], capture_output=True, text=True)
            lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
            if r.returncode == 0 and len(lines) == len(pairs) and all(ln == "ok" for ln in lines):
                return True
        payload = " ; ".join(f"dispatch {lg}" for _, lg in pairs)
        r = subprocess.run(["hyprctl", "--batch", payload], capture_output=True, text=True)
        lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        return r.returncode == 0 and len(lines) == len(pairs) and all(ln == "ok" for ln in lines)

    def focus_window(self, addr: str) -> bool:
        return self.dispatch(f'hl.dsp.focus({{ window = "address:{addr}" }})', f"focuswindow address:{addr}")

    def focus_workspace(self, ws_id: int) -> bool:
        return self.dispatch(f'hl.dsp.focus({{ workspace = "{ws_id}" }})', f"workspace {ws_id}")

    def focus_monitor(self, mon: str) -> bool:
        return self.dispatch(f'hl.dsp.focus({{ monitor = "{mon}" }})', f"focusmonitor {mon}")

    def move_ws_to_monitor(self, ws_id: int, mon: str) -> bool:
        return self.dispatch(
            f'hl.dsp.workspace.move({{ workspace = "{ws_id}", monitor = "{mon}" }})',
            f"moveworkspacetomonitor {ws_id} {mon}",
        )

    def move_window_to_ws_silent(self, ws_id: int, addr: str) -> bool:
        return self.dispatch(
            f'hl.dsp.window.move({{ workspace = "{ws_id}", follow = false, window = "address:{addr}" }})',
            f"movetoworkspacesilent {ws_id},address:{addr}",
        )

    def preselect(self, direction: str) -> bool:
        # direction: "r" for horizontal side-by-side split, "d" for vertical stacked split
        return self.dispatch(f'hl.dsp.layout("preselect {direction}")', f"layoutmsg preselect {direction}")

    def set_splitratio(self, ratio_0_to_1: float) -> bool:
        # Hyprland dwindle splitratio ranges 0.1..1.9 where 1.0 == 50/50
        hypr_ratio = round(max(0.1, min(1.9, ratio_0_to_1 * 2.0)), 3)
        return self.dispatch(f'hl.dsp.layout("splitratio exact {hypr_ratio}")', f"splitratio exact {hypr_ratio}")

    def resize_relative(self, addr: str, dx: int, dy: int) -> bool:
        return self.batch([
            (f'hl.dsp.focus({{ window = "address:{addr}" }})', f"focuswindow address:{addr}"),
            (f"hl.dsp.window.resize({{ x = {dx}, y = {dy}, relative = true }})", f"resizeactive {dx} {dy}"),
        ])

    def place_floating(self, addr: str, x: int, y: int, w: int, h: int) -> bool:
        return self.batch([
            (f'hl.dsp.focus({{ window = "address:{addr}" }})', f"focuswindow address:{addr}"),
            (f'hl.dsp.window.float({{ action = "set", window = "address:{addr}" }})', f"setfloating address:{addr}"),
            (f"hl.dsp.window.resize({{ x = {w}, y = {h}, exact = true }})", f"resizeactive exact {w} {h}"),
            (f"hl.dsp.window.move({{ x = {x}, y = {y}, exact = true }})", f"moveactive exact {x} {y}"),
        ])

    def clients(self) -> list[dict[str, Any]]:
        return self.json_cmd("clients")

    def monitors(self) -> list[dict[str, Any]]:
        return self.json_cmd("monitors")

    def workspaces(self) -> list[dict[str, Any]]:
        return self.json_cmd("workspaces")

    def activeworkspace(self) -> dict[str, Any]:
        return self.json_cmd("activeworkspace")


# ---------- Sway (oma-use bg) backend for isolated E2E testing ----------

class SwayBgBackend:
    """Adapts oma-use bg (Sway headless) to the same capture/restore model for isolated E2E testing."""

    def __init__(self, session: str = "default") -> None:
        self.session = session
        self.env = self._load_bg_env()
        self.swaysock = self.env.get("SWAYSOCK", "")
        if not self.swaysock:
            raise RuntimeError(f"oma-use bg session '{session}' is not running (run 'oma-use bg --session {session} start')")

    def _load_bg_env(self) -> dict[str, str]:
        base = Path(os.environ.get("OMA_USE_BG_STATE_DIR") or (Path.home() / ".local" / "state" / "oma-use" / "bg"))
        self.state_dir = base if self.session == "default" else base / "sessions" / self.session
        env_file = self.state_dir / "env"
        if not env_file.is_file():
            return {}
        out = dict(os.environ)
        # Never inherit live compositor / display env vars into the isolated bg display
        for live_key in (
            "HYPRLAND_INSTANCE_SIGNATURE",
            "HYPRLAND_CMD",
            "I3SOCK",
            "SWAYSOCK",
            "WAYLAND_DISPLAY",
            "DISPLAY",
            "AT_SPI_BUS_ADDRESS",
        ):
            out.pop(live_key, None)
        key_map = {
            "BG_RT_DIR": "XDG_RUNTIME_DIR",
            "BG_WAYLAND_DISPLAY": "WAYLAND_DISPLAY",
            "BG_SWAYSOCK": "SWAYSOCK",
            "BG_DISPLAY": "DISPLAY",
            "BG_DBUS_ADDRESS": "DBUS_SESSION_BUS_ADDRESS",
            "BG_ATSPI_ADDRESS": "AT_SPI_BUS_ADDRESS",
        }
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                out[k] = v
                if k in key_map:
                    if v:
                        out[key_map[k]] = v
                    else:
                        out.pop(key_map[k], None)
        return out

    def isolate_browser_cmd(self, cmd: list[str], home: Path | None = None) -> list[str]:
        """Force an isolated --user-data-dir for Chromium-family launches inside bg so SingletonSocket never leaks to live desktop."""
        if not cmd:
            return cmd
        exe = Path(cmd[0]).name.lower()
        chromium_exes = {"chromium", "chromium-browser", "brave", "brave-browser", "google-chrome", "google-chrome-stable", "vivaldi", "microsoft-edge"}
        if exe not in chromium_exes:
            return cmd
        h = (home or Path.home()).resolve()
        live_roots = [(h / rel).resolve() for rel in CHROMIUM_PROFILE_ROOTS.values()]
        fallback_prof = str(self.state_dir / "chromium-profile")

        def is_live_root(p_str: str) -> bool:
            try:
                rp = Path(p_str).expanduser().resolve()
                return any(rp == r or r in rp.parents for r in live_roots)
            except Exception:
                return True

        out = [cmd[0]]
        has_safe_udd = False
        has_ozone = False
        i = 1
        while i < len(cmd):
            a = cmd[i]
            if a.startswith("--user-data-dir="):
                val = a.split("=", 1)[1]
                if is_live_root(val):
                    out.append(f"--user-data-dir={fallback_prof}")
                else:
                    out.append(a)
                has_safe_udd = True
            elif a == "--user-data-dir" and i + 1 < len(cmd):
                val = cmd[i + 1]
                out.append("--user-data-dir")
                out.append(fallback_prof if is_live_root(val) else val)
                has_safe_udd = True
                i += 1
            else:
                if a.startswith("--ozone-platform"):
                    has_ozone = True
                out.append(a)
            i += 1
        if not has_safe_udd:
            out[1:1] = [f"--user-data-dir={fallback_prof}", "--no-first-run", "--no-default-browser-check"]
        if not has_ozone:
            out.insert(1, "--ozone-platform=wayland")
        return out

    def swaymsg(self, *args: str, parse_json: bool = False) -> Any:
        cmd = ["swaymsg", "-s", self.swaysock, *args]
        r = subprocess.run(cmd, capture_output=True, text=True, check=True, env=self.env)
        return json.loads(r.stdout) if parse_json else r.stdout

    def _walk_tree(self, node: dict[str, Any], ws_num: int | None = None, mon: str = "HEADLESS-1"):
        ntype = node.get("type")
        if ntype == "output":
            mon = node.get("name", mon)
        elif ntype == "workspace":
            num = node.get("num")
            if isinstance(num, int) and num > 0:
                ws_num = num
        if ntype in ("con", "floating_con") and node.get("pid"):
            rect = node.get("rect") or {}
            cls = node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""
            yield {
                "address": str(node["id"]),
                "workspace": {"id": ws_num or 1, "name": str(ws_num or 1)},
                "monitor": mon,
                "at": [int(rect.get("x", 0)), int(rect.get("y", 0))],
                "size": [int(rect.get("width", 1)), int(rect.get("height", 1))],
                "class": cls,
                "initialClass": cls,
                "title": node.get("name") or "",
                "floating": ntype == "floating_con",
                "fullscreen": 1 if node.get("fullscreen_mode") else 0,
                "pid": int(node.get("pid", 0)),
            }
        for key in ("nodes", "floating_nodes"):
            for ch in node.get(key) or []:
                yield from self._walk_tree(ch, ws_num, mon)

    def clients(self) -> list[dict[str, Any]]:
        tree = self.swaymsg("-t", "get_tree", parse_json=True)
        return list(self._walk_tree(tree))

    def monitors(self) -> list[dict[str, Any]]:
        outs = self.swaymsg("-t", "get_outputs", parse_json=True)
        res = []
        for o in outs:
            rect = o.get("rect") or {}
            cur_ws = o.get("current_workspace")
            ws_id = int(cur_ws) if cur_ws and str(cur_ws).isdigit() else 1
            res.append({
                "name": o.get("name", "HEADLESS-1"),
                "width": int(rect.get("width", 1920)),
                "height": int(rect.get("height", 1080)),
                "x": int(rect.get("x", 0)),
                "y": int(rect.get("y", 0)),
                "scale": float(o.get("scale", 1.0)),
                "focused": bool(o.get("focused", False)),
                "activeWorkspace": {"id": ws_id, "name": str(ws_id)},
            })
        return res

    def workspaces(self) -> list[dict[str, Any]]:
        wss = self.swaymsg("-t", "get_workspaces", parse_json=True)
        clients = self.clients()
        res = []
        for w in wss:
            wid = int(w.get("num", 1))
            cnt = sum(1 for c in clients if c["workspace"]["id"] == wid)
            res.append({
                "id": wid,
                "name": str(w.get("name", wid)),
                "monitor": w.get("output", "HEADLESS-1"),
                "windows": cnt,
                "tiledLayout": "dwindle",
            })
        return res

    def focus_window(self, con_id: str) -> None:
        self.swaymsg(f"[con_id={con_id}] focus")

    def focus_workspace(self, ws_id: int) -> None:
        self.swaymsg(f"workspace number {ws_id}")

    def split_dir(self, direction: str) -> None:
        # In Sway: splith puts next window to the right; splitv puts next window below
        self.swaymsg("splith" if direction == "h" else "splitv")

    def move_window_to_ws(self, ws_id: int, con_id: str) -> None:
        self.swaymsg(f"[con_id={con_id}] move container to workspace number {ws_id}")

    def resize_set(self, con_id: str, width: int | None, height: int | None) -> None:
        if width is not None:
            self.swaymsg(f"[con_id={con_id}] resize set width {max(50, int(width))} px")
        if height is not None:
            self.swaymsg(f"[con_id={con_id}] resize set height {max(50, int(height))} px")


# ---------- Capture ----------

def capture_snapshot(
    backend: HyprBackend | SwayBgBackend,
    pins: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    terminal_apps = cfg.get("terminal_apps") if isinstance(cfg.get("terminal_apps"), list) else []
    monitors_raw = backend.monitors()
    workspaces_raw = backend.workspaces()
    clients_raw = backend.clients()
    proc_info, children = scan_proc_table()
    desktop_wm, desktop_name = build_desktop_index()

    monitors = []
    for m in monitors_raw:
        monitors.append({
            "name": m.get("name"),
            "width": m.get("width"),
            "height": m.get("height"),
            "x": m.get("x", 0),
            "y": m.get("y", 0),
            "scale": m.get("scale", 1.0),
            "focused": bool(m.get("focused", False)),
            "activeWorkspace": (m.get("activeWorkspace") or {}).get("id"),
        })

    ws_meta_by_id = {w.get("id"): w for w in workspaces_raw if isinstance(w.get("id"), int)}
    clients_by_ws: dict[int, list[dict[str, Any]]] = {}
    for c in clients_raw:
        ws_id = (c.get("workspace") or {}).get("id")
        if not isinstance(ws_id, int) or ws_id <= 0:
            continue  # Skip special workspaces like scratchpad (-99)
        clients_by_ws.setdefault(ws_id, []).append(c)

    # Pre-match regular Chromium-family browser windows across all workspaces to their SNSS session tabs
    browser_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in clients_raw:
        ws_id = (c.get("workspace") or {}).get("id")
        if not isinstance(ws_id, int) or ws_id <= 0:
            continue
        cls_l = (c.get("class") or "").lower()
        if cls_l not in BROWSER_CLASSES:
            continue
        exe = BROWSER_CLASSES[cls_l]
        if exe not in CHROMIUM_PROFILE_ROOTS:
            continue
        pid = c.get("pid")
        cmdline = (proc_info.get(pid) or {}).get("cmdline") or [] if isinstance(pid, int) and pid > 0 else []
        udd, prof, _ = parse_browser_profile_from_cmdline(exe, cmdline)
        key = (exe, str(udd) if udd else "", prof)
        browser_groups.setdefault(key, []).append(c)

    browser_matches: dict[str, dict[str, Any]] = {}
    for (exe, udd_str, prof), grp_clients in browser_groups.items():
        if not udd_str:
            continue
        snss_wins = load_chromium_session_windows(Path(udd_str), prof)
        if snss_wins:
            grp_sorted = sorted(
                grp_clients,
                key=lambda x: ((x.get("workspace") or {}).get("id", 0), (x.get("at") or [0, 0])[0], (x.get("at") or [0, 0])[1]),
            )
            browser_matches.update(match_browser_windows_to_snss(grp_sorted, snss_wins))

    workspaces_out = []
    for ws_id in sorted(clients_by_ws.keys()):
        ws_meta = ws_meta_by_id.get(ws_id, {})
        tiled_wins = []
        floating_wins = []
        for c in clients_by_ws[ws_id]:
            pid = c.get("pid")
            cls_l = (c.get("class") or "").lower()
            icls_l = (c.get("initialClass") or cls_l).lower()
            is_term = cls_l in TERMINAL_CLASSES or icls_l in TERMINAL_CLASSES
            ptree = build_proc_tree(pid, proc_info, children, max_depth=8 if is_term else 0) if isinstance(pid, int) and pid > 0 else None
            launch = resolve_launch_spec(
                c,
                ptree,
                desktop_wm,
                desktop_name,
                pins=pins,
                terminal_apps=terminal_apps,
                browser_session_match=browser_matches.get(str(c.get("address") or "")),
            )
            entry = {
                "address": c.get("address"),
                "class": c.get("class") or "",
                "initialClass": c.get("initialClass") or "",
                "title": c.get("title") or "",
                "at": c.get("at") or [0, 0],
                "size": c.get("size") or [0, 0],
                "floating": bool(c.get("floating", False)),
                "fullscreen": int(c.get("fullscreen", 0) or 0),
                "launch": launch,
            }
            if entry["floating"]:
                floating_wins.append(entry)
            else:
                tiled_wins.append(entry)

        tree = extract_dwindle_tree(tiled_wins)
        workspaces_out.append({
            "id": ws_id,
            "name": ws_meta.get("name", str(ws_id)),
            "monitor": ws_meta.get("monitor", ""),
            "tiledLayout": ws_meta.get("tiledLayout", "dwindle"),
            "tree": tree,
            "floating": floating_wins,
        })

    layout_opts: dict[str, Any] = {}
    if isinstance(backend, HyprBackend):
        for opt in ("general:layout", "dwindle:preserve_split", "dwindle:force_split", "dwindle:smart_split"):
            val = backend.get_option(opt)
            if val is not None:
                layout_opts[opt] = val

    return {
        "schemaVersion": 1,
        "capturedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hostname": os.uname().nodename,
        "backend": "sway-bg" if isinstance(backend, SwayBgBackend) else "hyprland",
        "layoutOptions": layout_opts,
        "monitors": monitors,
        "workspaces": workspaces_out,
    }


def save_named_snapshot(
    name: str,
    snap: dict[str, Any],
    force: bool = False,
) -> tuple[bool, Path, str]:
    validate_name(name)
    d = layouts_dir()
    target = d / f"{name}.json"
    new_count = count_snapshot_windows(snap)

    existing_count = 0
    if target.is_file():
        try:
            existing_count = count_snapshot_windows(json.loads(target.read_text(encoding="utf-8")))
        except Exception:
            existing_count = 0

    if not force and new_count == 0 and existing_count > 0:
        return False, target, f"refused to overwrite non-empty '{name}' ({existing_count} windows) with empty desktop (use --force to override)"

    # Rotate last -> prev before replacing a valid non-empty last.json
    if name == "last" and target.is_file() and existing_count > 0:
        prev = d / "prev.json"
        try:
            shutil.copy2(target, prev)
            os.chmod(prev, 0o600)
        except OSError:
            pass

    atomic_write_json(target, snap, mode=0o600)
    return True, target, f"saved {new_count} windows across {len(snap.get('workspaces', []))} workspaces"


# ---------- Pre-restore service readiness wait (config-driven) ----------

def load_service_health_urls(
    wait_cfg: dict[str, Any],
    snap: dict[str, Any],
    home: Path | None = None,
) -> dict[str, str]:
    """Resolve label -> http(s) health URL from config (never reads or retains auth keys)."""
    h = home or Path.home()
    out: dict[str, str] = {}

    for u in wait_cfg.get("urls") or []:
        if isinstance(u, str):
            us = u.strip()
            if us.startswith("http://") or us.startswith("https://"):
                out[us] = us

    when_app = wait_cfg.get("when_app")
    matching_launches: list[dict[str, Any]] = []
    for ws in snap.get("workspaces") or []:
        for leaf in list(iter_tree_leaves(ws.get("tree"))) + list(ws.get("floating") or []):
            launch = leaf.get("launch") or {}
            meta = launch.get("meta") or {}
            if when_app:
                if meta.get("app") == when_app or launch.get("kind") == when_app:
                    matching_launches.append(launch)
            else:
                matching_launches.append(launch)

    if when_app and not matching_launches:
        return {}

    for src in wait_cfg.get("endpoint_sources") or []:
        if not isinstance(src, dict):
            continue
        meta_field = str(src.get("match_meta_field") or "host")
        targets: set[str] = set()
        for launch in matching_launches:
            val = (launch.get("meta") or {}).get(meta_field)
            if isinstance(val, str) and val:
                targets.add(val)

        id_field = str(src.get("id_field") or "id")
        url_field = str(src.get("url_field") or "url")
        health_path = str(src.get("health_path") or "")
        if health_path and not health_path.startswith("/"):
            health_path = "/" + health_path

        dir_env = src.get("dir_env")
        env_dir = os.environ.get(dir_env) if isinstance(dir_env, str) and dir_env else None
        dirs: list[tuple[Path, str]] = []
        if env_dir:
            dirs.append((Path(env_dir).expanduser(), "*.json"))
        else:
            for dspec in src.get("dirs") or []:
                if isinstance(dspec, str):
                    p = (h / dspec[2:]) if dspec.startswith("~/") else Path(dspec).expanduser()
                    dirs.append((p, "*.json"))
                elif isinstance(dspec, dict) and dspec.get("path"):
                    raw_p = str(dspec["path"])
                    p = (h / raw_p[2:]) if raw_p.startswith("~/") else Path(raw_p).expanduser()
                    dirs.append((p, str(dspec.get("glob") or "*.json")))

        by_id: dict[str, str] = {}
        for d, pat in dirs:
            if not d.is_dir():
                continue
            for p in sorted(d.glob(pat)):
                try:
                    if not p.is_file() or p.stat().st_size > 8192:
                        continue
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    rid = str(raw.get(id_field) or "").strip().lower()
                    url = str(raw.get(url_field) or "").strip().rstrip("/")
                    if rid and (url.startswith("http://") or url.startswith("https://")):
                        by_id[rid] = f"{url}{health_path}"
                except Exception:
                    continue

        matched_any = False
        if targets:
            for t in sorted(targets):
                tl = t.lower()
                if tl in by_id:
                    out[t] = by_id[tl]
                    matched_any = True
                else:
                    matched = next((u for rid, u in by_id.items() if rid.startswith(tl)), None)
                    if matched:
                        out[t] = matched
                        matched_any = True
        elif not when_app:
            for rid, u in by_id.items():
                out[rid] = u
                matched_any = True

        fallback_url = src.get("fallback_url")
        if not matched_any and isinstance(fallback_url, str):
            fu = fallback_url.strip()
            if fu.startswith("http://") or fu.startswith("https://"):
                out["local"] = fu

    return out


def probe_http_ok(url: str, timeout: float = 1.5) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def wait_for_services_ready(
    snap: dict[str, Any],
    wait_cfg: dict[str, Any] | list[str] | None = None,
    timeout_sec: float | None = None,
    poll_sec: float | None = None,
    probe_fn=probe_http_ok,
    home: Path | None = None,
) -> dict[str, Any]:
    """Wait for user-configured HTTP health endpoints to answer before launching windows."""
    if not wait_cfg:
        return {"checked": False, "waitedSec": 0.0, "ready": [], "pending": []}
    if isinstance(wait_cfg, list):
        wait_cfg = {"urls": wait_cfg}
    if not isinstance(wait_cfg, dict):
        return {"checked": False, "waitedSec": 0.0, "ready": [], "pending": []}

    urls = load_service_health_urls(wait_cfg, snap, home=home)
    if not urls:
        return {"checked": False, "waitedSec": 0.0, "ready": [], "pending": []}

    if timeout_sec is None:
        env_t = os.environ.get("OMA_USE_SERVICE_WAIT_SEC")
        if env_t is not None:
            try:
                timeout_sec = float(env_t)
            except ValueError:
                timeout_sec = 25.0
        else:
            try:
                timeout_sec = float(wait_cfg.get("timeout_sec", 25.0))
            except (TypeError, ValueError):
                timeout_sec = 25.0

    if poll_sec is None:
        try:
            poll_sec = float(wait_cfg.get("poll_sec", 0.5))
        except (TypeError, ValueError):
            poll_sec = 0.5

    start = time.monotonic()
    deadline = start + max(0.0, timeout_sec)
    ready: set[str] = set()
    while True:
        for label, url in urls.items():
            if label not in ready and probe_fn(url):
                ready.add(label)
        if len(ready) == len(urls) or time.monotonic() >= deadline:
            break
        time.sleep(min(poll_sec, max(0.05, deadline - time.monotonic())))

    waited = round(time.monotonic() - start, 2)
    pending = sorted(label for label in urls if label not in ready)
    if waited >= 0.4:
        print(
            f"oma-use layout restore: service health wait {waited}s (ready={sorted(ready)}, pending={pending})",
            file=sys.stderr,
        )
    return {"checked": True, "waitedSec": waited, "ready": sorted(ready), "pending": pending}


# ---------- Restore ----------

def _spawn_process(cmd: list[str], cwd: str | None = None, env: dict[str, str] | None = None) -> None:
    if not cmd:
        return
    work_dir = cwd if cwd and os.path.isdir(cwd) else str(Path.home())
    subprocess.Popen(
        cmd,
        cwd=work_dir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _wait_new_windows(
    backend: HyprBackend | SwayBgBackend,
    known_addrs: set[str],
    timeout_sec: float = 10.0,
    expected_class: str | None = None,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        clients = backend.clients()
        added = [c for c in clients if str(c.get("address")) not in known_addrs]
        if added:
            # Prefer exact class match if multiple windows appeared at once
            if expected_class:
                cls_l = expected_class.lower()
                matched = [c for c in added if (c.get("class") or "").lower() == cls_l]
                if matched:
                    return matched + [c for c in added if c not in matched]
            return added
        time.sleep(0.12)
    return []


def restore_snapshot(
    snap: dict[str, Any],
    backend: HyprBackend | SwayBgBackend,
    dry_run: bool = False,
    only_workspace: int | None = None,
    timeout_sec: float = 12.0,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    workspaces = snap.get("workspaces") or []
    if only_workspace is not None:
        workspaces = [w for w in workspaces if w.get("id") == only_workspace]

    plan_ops: list[dict[str, Any]] = []
    spawned_count = 0
    failed_count = 0

    if dry_run:
        for ws in workspaces:
            ws_id = ws["id"]
            for leaf in iter_tree_leaves(ws.get("tree")):
                plan_ops.append({
                    "workspace": ws_id,
                    "class": leaf.get("class"),
                    "cmd": (leaf.get("launch") or {}).get("cmd"),
                    "floating": False,
                })
            for flt in ws.get("floating") or []:
                plan_ops.append({
                    "workspace": ws_id,
                    "class": flt.get("class"),
                    "cmd": (flt.get("launch") or {}).get("cmd"),
                    "floating": True,
                })
        return {"dryRun": True, "workspaces": len(workspaces), "plannedWindows": len(plan_ops), "ops": plan_ops}

    if isinstance(backend, HyprBackend):
        cfg = config if config is not None else load_config()
        wait_for_services_ready(snap, cfg.get("wait_for_services"))

    live_monitors = {m.get("name") for m in backend.monitors()}
    known_addrs: set[str] = {str(c.get("address")) for c in backend.clients()}
    # Bonus windows spawned by multi-window browsers (e.g. Brave session restore)
    unassigned_bonus: list[dict[str, Any]] = []
    launched_browsers: set[str] = set()
    env = backend.env if isinstance(backend, SwayBgBackend) else None

    def launch_leaf(ws_id: int, win: dict[str, Any], preselect_dir: str | None = None, anchor_addr: str | None = None) -> str | None:
        nonlocal spawned_count, failed_count
        launch = win.get("launch") or {}
        cmd = list(launch.get("cmd") or [])
        cwd = launch.get("cwd")
        cls = (win.get("class") or "").lower()

        has_explicit_urls = bool((launch.get("meta") or {}).get("urls"))

        # Check if a bonus window of this browser class already spawned earlier (only for blank/non-URL slots)
        if not has_explicit_urls:
            for idx, b in enumerate(unassigned_bonus):
                if (b.get("class") or "").lower() == cls and cls in BROWSER_CLASSES:
                    adopted = unassigned_bonus.pop(idx)
                    addr = str(adopted["address"])
                    if isinstance(backend, HyprBackend):
                        if anchor_addr and preselect_dir:
                            backend.focus_window(anchor_addr)
                            backend.preselect(preselect_dir)
                        backend.move_window_to_ws_silent(ws_id, addr)
                    else:
                        backend.move_window_to_ws(ws_id, addr)
                    spawned_count += 1
                    return addr

        if launch.get("kind") == "browser":
            if not has_explicit_urls and cls not in launched_browsers and launch.get("first_cmd"):
                cmd = list(launch["first_cmd"])
            launched_browsers.add(cls)

        if not cmd:
            failed_count += 1
            return None

        if isinstance(backend, HyprBackend):
            backend.focus_workspace(ws_id)
            if anchor_addr and preselect_dir:
                backend.focus_window(anchor_addr)
                backend.preselect(preselect_dir)
        else:
            backend.focus_workspace(ws_id)
            if anchor_addr and preselect_dir:
                backend.focus_window(anchor_addr)
                backend.split_dir("h" if preselect_dir == "r" else "v")

        if isinstance(backend, SwayBgBackend):
            cmd = backend.isolate_browser_cmd(cmd)

        _spawn_process(cmd, cwd=cwd, env=env)
        added = _wait_new_windows(backend, known_addrs, timeout_sec=timeout_sec, expected_class=cls)
        if not added:
            failed_count += 1
            return None

        primary = added[0]
        for a in added:
            known_addrs.add(str(a["address"]))
        for extra in added[1:]:
            unassigned_bonus.append(extra)

        addr = str(primary["address"])
        # Ensure window is on the target workspace
        if (primary.get("workspace") or {}).get("id") != ws_id:
            if isinstance(backend, HyprBackend):
                if anchor_addr and preselect_dir:
                    backend.focus_window(anchor_addr)
                    backend.preselect(preselect_dir)
                backend.move_window_to_ws_silent(ws_id, addr)
            else:
                backend.move_window_to_ws(ws_id, addr)
        spawned_count += 1
        return addr

    def build_node(ws_id: int, node: dict[str, Any], existing_anchor: str | None) -> str | None:
        if node.get("type") == "leaf":
            if existing_anchor is not None:
                return existing_anchor
            return launch_leaf(ws_id, node["window"])

        # Internal split node: dir="h" -> preselect "r"; dir="v" -> preselect "d"
        split_dir = node.get("dir", "h")
        ratio = float(node.get("ratio", 0.5))
        presel = "r" if split_dir == "h" else "d"

        if existing_anchor is None:
            first_win = first_leaf(node["first"])
            existing_anchor = launch_leaf(ws_id, first_win)
            if existing_anchor is None:
                return build_node(ws_id, node["second"], None)

        second_win = first_leaf(node["second"])
        second_anchor = launch_leaf(ws_id, second_win, preselect_dir=presel, anchor_addr=existing_anchor)

        # Apply exact split ratio if non-50/50
        if second_anchor and abs(ratio - 0.5) > 0.02:
            if isinstance(backend, HyprBackend):
                backend.focus_window(existing_anchor)
                backend.set_splitratio(ratio)
            elif isinstance(backend, SwayBgBackend):
                # Compute target px from saved bounding boxes
                f_leaves = list(iter_tree_leaves(node["first"]))
                if f_leaves:
                    rects = [_rect(w) for w in f_leaves]
                    if split_dir == "h":
                        target_w = max(r[2] for r in rects) - min(r[0] for r in rects)
                        backend.resize_set(existing_anchor, target_w, None)
                    else:
                        target_h = max(r[3] for r in rects) - min(r[1] for r in rects)
                        backend.resize_set(existing_anchor, None, target_h)

        # Recurse into children
        build_node(ws_id, node["first"], existing_anchor)
        if second_anchor:
            build_node(ws_id, node["second"], second_anchor)
        return existing_anchor

    for ws in workspaces:
        ws_id = ws["id"]
        mon = ws.get("monitor") or ""
        if isinstance(backend, HyprBackend):
            backend.focus_workspace(ws_id)
            if mon and mon in live_monitors:
                backend.move_ws_to_monitor(ws_id, mon)
                backend.focus_workspace(ws_id)
        else:
            backend.focus_workspace(ws_id)

        tree = ws.get("tree")
        if tree:
            build_node(ws_id, tree, None)

        # Floating windows
        for flt in ws.get("floating") or []:
            addr = launch_leaf(ws_id, flt)
            if addr and isinstance(backend, HyprBackend):
                at = flt.get("at") or [100, 100]
                sz = flt.get("size") or [800, 600]
                backend.place_floating(addr, int(at[0]), int(at[1]), int(sz[0]), int(sz[1]))

    # Restore saved active workspaces on each monitor
    if isinstance(backend, HyprBackend):
        focused_mon = None
        for m in snap.get("monitors") or []:
            mname = m.get("name")
            aws = m.get("activeWorkspace")
            if mname and mname in live_monitors and isinstance(aws, int) and aws > 0:
                backend.focus_monitor(mname)
                backend.focus_workspace(aws)
                if m.get("focused"):
                    focused_mon = mname
        if focused_mon and focused_mon in live_monitors:
            backend.focus_monitor(focused_mon)
    else:
        for m in snap.get("monitors") or []:
            aws = m.get("activeWorkspace")
            if isinstance(aws, int) and aws > 0:
                backend.focus_workspace(aws)

    return {
        "restored": True,
        "workspaces": len(workspaces),
        "spawned": spawned_count,
        "failed": failed_count,
    }


# ---------- Auto-save & Auto-restore systemd user units ----------

WATCH_UNIT = "oma-use-layout-watch.service"
RESTORE_UNIT = "oma-use-layout-restore.service"


def oma_use_bin_path() -> str:
    found = shutil.which("oma-use")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "oma-use"
    if local.exists():
        return str(local)
    return str(Path(__file__).resolve().parent.parent / "bin" / "oma-use")


def install_systemd_units(enable: bool, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    udir = systemd_user_dir()
    udir.mkdir(parents=True, exist_ok=True)
    oma_bin = oma_use_bin_path()
    active_cfg = cfg if cfg is not None else load_config()
    extra_after = [
        u.strip()
        for u in (active_cfg.get("restore_after_units") or [])
        if isinstance(u, str) and re.fullmatch(r"[A-Za-z0-9@._:-]+", u.strip())
    ]
    after_units = " ".join(
        ["graphical-session.target", "wayland-session-waitenv.service", "wayland-wm-app-daemon.service", *extra_after]
    )

    watch_unit_text = f"""[Unit]
Description=oma-use automatic Hyprland layout snapshot watcher
After=graphical-session.target wayland-session-waitenv.service
ConditionEnvironment=WAYLAND_DISPLAY
ConditionEnvironment=HYPRLAND_INSTANCE_SIGNATURE

[Service]
Type=simple
ExecStart={shlex.quote(oma_bin)} layout watch
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target
"""

    restore_unit_text = f"""[Unit]
Description=oma-use automatic Hyprland layout restore once per boot
After={after_units}
ConditionEnvironment=WAYLAND_DISPLAY
ConditionEnvironment=HYPRLAND_INSTANCE_SIGNATURE

[Service]
Type=oneshot
KillMode=process
ExecStart={shlex.quote(oma_bin)} layout restore --once

[Install]
WantedBy=graphical-session.target
"""
    (udir / WATCH_UNIT).write_text(watch_unit_text, encoding="utf-8")
    (udir / RESTORE_UNIT).write_text(restore_unit_text, encoding="utf-8")

    # Allow unit tests to skip live systemctl calls via env var
    if os.environ.get("OMA_USE_SKIP_SYSTEMCTL") == "1":
        return {"systemctl": "skipped", "enabled": enable}

    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    if enable:
        subprocess.run(["systemctl", "--user", "enable", RESTORE_UNIT], capture_output=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", WATCH_UNIT], capture_output=True)
    else:
        subprocess.run(["systemctl", "--user", "disable", "--now", WATCH_UNIT], capture_output=True)
        subprocess.run(["systemctl", "--user", "disable", RESTORE_UNIT], capture_output=True)
    return {"systemctl": "ok", "enabled": enable}


def unit_state(unit: str) -> str:
    if os.environ.get("OMA_USE_SKIP_SYSTEMCTL") == "1":
        return "skipped"
    r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
    act = (r.stdout or "").strip() or "inactive"
    r2 = subprocess.run(["systemctl", "--user", "is-enabled", unit], capture_output=True, text=True)
    en = (r2.stdout or "").strip() or "disabled"
    return f"{en}/{act}"


# ---------- Hyprland socket2 watcher daemon ----------

def hyprland_socket2_path() -> Path | None:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not sig:
        hypr_dir = Path(rt) / "hypr"
        if hypr_dir.is_dir():
            cands = sorted(hypr_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
            for c in cands:
                if (c / ".socket2.sock").exists():
                    return c / ".socket2.sock"
        return None
    p = Path(rt) / "hypr" / sig / ".socket2.sock"
    return p if p.exists() else None


def cmd_watch(args: argparse.Namespace) -> int:
    stop_flag = False

    def _handle_stop(_signum, _frame):
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    guard = ShutdownGuard()
    backend = HyprBackend()

    while not stop_flag:
        sock_path = hyprland_socket2_path()
        if not sock_path:
            time.sleep(2.0)
            continue

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(str(sock_path))
            sock.settimeout(0.5)
            buf = b""
            dirty_since: float | None = None
            dirty_delay: float = 2.0

            while not stop_flag:
                try:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        text = line.decode("utf-8", errors="ignore")
                        ev = text.split(">>", 1)[0]
                        if ev == "closewindow":
                            guard.record_close()
                        if ev in LAYOUT_EVENTS:
                            dirty_since = time.monotonic()
                            dirty_delay = float(load_config().get("debounce_sec", 2.0))
                        elif ev in ("windowtitle", "windowtitlev2"):
                            # Browser tab/URL navigations flush SNSS after a few seconds; schedule a gentle save
                            if dirty_since is None:
                                dirty_since = time.monotonic()
                                dirty_delay = 6.0
                except socket.timeout:
                    pass

                if dirty_since is not None:
                    cfg = load_config()
                    if time.monotonic() - dirty_since >= dirty_delay:
                        dirty_since = None
                        if not cfg.get("auto_save", False):
                            continue
                        if is_restore_in_progress():
                            continue
                        stopping, _reason = is_system_stopping()
                        if stopping:
                            continue
                        try:
                            snap = capture_snapshot(backend)
                        except Exception:
                            continue
                        live_cnt = count_snapshot_windows(snap)
                        target_name = cfg.get("default_name") or "last"
                        saved_cnt = 0
                        existing_p = layouts_dir() / f"{target_name}.json"
                        if existing_p.is_file():
                            try:
                                saved_cnt = count_snapshot_windows(json.loads(existing_p.read_text(encoding="utf-8")))
                            except Exception:
                                saved_cnt = 0
                        allowed, _why = guard.evaluate(live_cnt, saved_cnt, system_stopping=stopping)
                        if allowed:
                            save_named_snapshot(target_name, snap, force=False)
        except OSError:
            time.sleep(2.0)
        finally:
            try:
                sock.close()
            except OSError:
                pass
    return 0


# ---------- CLI commands ----------

def format_tree_lines(node: dict[str, Any] | None, indent: int = 0) -> list[str]:
    if not node:
        return []
    pad = "  " * indent
    if node.get("type") == "split":
        label = "H (left|right)" if node.get("dir") == "h" else "V (top/bottom)"
        out = [f"{pad}[split {label} ratio={node.get('ratio', 0.5):.2f}]"]
        out.extend(format_tree_lines(node.get("first"), indent + 1))
        out.extend(format_tree_lines(node.get("second"), indent + 1))
        return out
    w = node.get("window") or {}
    launch = w.get("launch") or {}
    meta = launch.get("meta") or {}
    extra = ""
    if launch.get("kind") == "terminal-app" or meta.get("app"):
        app_name = meta.get("app") or launch.get("kind")
        details = " ".join(f"{k}={v}" for k, v in meta.items() if k not in ("app", "cwd") and v)
        extra = f" -> {app_name} {details}".rstrip()
    elif launch.get("kind") == "browser":
        urls = meta.get("urls") or []
        if urls:
            hosts = [urllib.parse.urlsplit(u).netloc or urllib.parse.urlsplit(u).scheme for u in urls]
            extra = f" -> {meta.get('browser', 'browser')} ({len(urls)} tab(s): {', '.join(hosts[:4])})"
        else:
            extra = f" -> {' '.join(launch.get('cmd') or [])}"
    elif launch.get("cmd"):
        extra = f" -> {' '.join(launch['cmd'][:3])}"
    return [f"{pad}- {w.get('class')} {w.get('size')} at {w.get('at')} ({w.get('title', '')[:40]}){extra}"]


def cmd_save(args: argparse.Namespace) -> int:
    name = validate_name(args.name or load_config().get("default_name") or "last")
    pins = None
    if args.pin_file:
        pins = json.loads(Path(args.pin_file).read_text(encoding="utf-8"))
    backend: HyprBackend | SwayBgBackend = SwayBgBackend(args.bg) if args.bg else HyprBackend()
    snap = capture_snapshot(backend, pins=pins)
    ok, path, msg = save_named_snapshot(name, snap, force=args.force)
    if args.json:
        print(json.dumps({"ok": ok, "name": name, "path": str(path), "message": msg, "windows": count_snapshot_windows(snap)}, indent=2))
    else:
        print(f"oma-use layout save [{name}]: {msg} ({path})")
    return 0 if ok else 1


def cmd_restore(args: argparse.Namespace) -> int:
    cfg = load_config()
    name = validate_name(args.name or cfg.get("default_name") or "last")

    if args.once:
        if not cfg.get("auto_restore", False):
            if args.json:
                print(json.dumps({"skipped": True, "reason": "auto_restore_off"}))
            return 0
        marker = boot_marker_path()
        if marker.exists():
            if args.json:
                print(json.dumps({"skipped": True, "reason": "already_restored_this_boot", "marker": str(marker)}))
            return 0
        # Wait briefly for Hyprland monitors to settle after boot
        backend_probe = HyprBackend()
        for _ in range(20):
            try:
                if backend_probe.monitors():
                    break
            except Exception:
                pass
            time.sleep(0.5)
        # Skip if user already has >= 2 windows open
        try:
            existing = backend_probe.clients()
            if len(existing) >= 2:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(f"skipped_existing_windows={len(existing)} at {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n", encoding="utf-8")
                if args.json:
                    print(json.dumps({"skipped": True, "reason": "windows_already_open", "count": len(existing)}))
                return 0
        except Exception:
            pass
        # Stamp per-boot marker BEFORE launching so reloads/crashes never double-launch
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"restored={name} at {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n", encoding="utf-8")

    snap_path = layouts_dir() / f"{name}.json"
    if not snap_path.is_file():
        # Fall back to prev.json if last.json is missing
        if name == "last" and (layouts_dir() / "prev.json").is_file():
            snap_path = layouts_dir() / "prev.json"
        else:
            msg = f"layout snapshot '{name}' not found at {snap_path}"
            if args.json:
                print(json.dumps({"ok": False, "error": msg}))
            else:
                print(f"oma-use layout restore: {msg}", file=sys.stderr)
            return 0 if args.once else 1

    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    backend: HyprBackend | SwayBgBackend = SwayBgBackend(args.bg) if args.bg else HyprBackend()
    lock = restore_lock_path()
    lock_written = False
    if not args.dry_run and not args.bg:
        try:
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_text(f"pid={os.getpid()} name={name}\n", encoding="utf-8")
            lock_written = True
        except OSError:
            pass
    try:
        res = restore_snapshot(snap, backend, dry_run=args.dry_run, only_workspace=args.workspace, config=cfg)
        if args.once and not args.dry_run and res.get("spawned", 0) > 0:
            # Give newly spawned apps a moment to initialize and write state files before watcher resumes
            try:
                settle_sec = max(0.0, float(cfg.get("post_restore_settle_sec", 2.0)))
            except (TypeError, ValueError):
                settle_sec = 2.0
            if settle_sec > 0:
                time.sleep(settle_sec)
    finally:
        if lock_written:
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                pass
    res["name"] = name
    res["path"] = str(snap_path)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        if args.dry_run:
            print(f"DRY RUN [{name}]: {res['plannedWindows']} windows across {res['workspaces']} workspaces")
            for op in res["ops"]:
                print(f"  WS {op['workspace']} | {op['class']} | cmd={op['cmd']}")
        else:
            print(f"oma-use layout restore [{name}]: spawned {res['spawned']} windows across {res['workspaces']} workspaces (failed={res['failed']})")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    d = layouts_dir()
    items = []
    if d.is_dir():
        for p in sorted(d.glob("*.json")):
            try:
                snap = json.loads(p.read_text(encoding="utf-8"))
                items.append({
                    "name": p.stem,
                    "path": str(p),
                    "capturedAt": snap.get("capturedAt", ""),
                    "workspaces": len(snap.get("workspaces") or []),
                    "windows": count_snapshot_windows(snap),
                })
            except Exception:
                continue
    if args.json:
        print(json.dumps(items, indent=2))
    else:
        if not items:
            print("No saved layouts yet (run 'oma-use layout save').")
            return 0
        for it in items:
            print(f"  {it['name']:<14} {it['windows']:>2} windows  {it['workspaces']} ws  {it['capturedAt']}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    name = validate_name(args.name or load_config().get("default_name") or "last")
    p = layouts_dir() / f"{name}.json"
    if not p.is_file():
        print(f"oma-use layout show: '{name}' not found ({p})", file=sys.stderr)
        return 1
    snap = json.loads(p.read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(snap, indent=2))
        return 0
    print(f"Layout: {name} ({p})")
    print(f"Captured: {snap.get('capturedAt')}  Host: {snap.get('hostname')}  Windows: {count_snapshot_windows(snap)}")
    for m in snap.get("monitors") or []:
        print(f"  Monitor {m.get('name')} {m.get('width')}x{m.get('height')} at ({m.get('x')},{m.get('y')}) activeWS={m.get('activeWorkspace')}")
    for ws in snap.get("workspaces") or []:
        print(f"\nWS {ws['id']} (monitor={ws.get('monitor')}, layout={ws.get('tiledLayout')}):")
        for ln in format_tree_lines(ws.get("tree"), indent=1):
            print(ln)
        for flt in ws.get("floating") or []:
            print(f"  [floating] {flt.get('class')} {flt.get('size')} at {flt.get('at')} -> {(flt.get('launch') or {}).get('cmd')}")
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
    action = args.action
    cfg = load_config()
    if action == "on":
        cfg["auto_save"] = True
        cfg["auto_restore"] = True
        save_config(cfg)
        unit_res = install_systemd_units(enable=True, cfg=cfg)
        out = {
            "auto": "on",
            "config": str(config_path()),
            "auto_save": True,
            "auto_restore": True,
            "watch_unit": unit_state(WATCH_UNIT),
            "restore_unit": unit_state(RESTORE_UNIT),
            "systemd": unit_res,
        }
        if args.json:
            print(json.dumps(out, indent=2))
        else:
            print("oma-use layout auto: ON (auto-save watcher + once-per-boot restore enabled)")
            print(f"  config:  {out['config']}")
            print(f"  watch:   {out['watch_unit']}")
            print(f"  restore: {out['restore_unit']}")
        return 0

    if action == "off":
        cfg["auto_save"] = False
        cfg["auto_restore"] = False
        save_config(cfg)
        unit_res = install_systemd_units(enable=False, cfg=cfg)
        out = {
            "auto": "off",
            "config": str(config_path()),
            "auto_save": False,
            "auto_restore": False,
            "watch_unit": unit_state(WATCH_UNIT),
            "restore_unit": unit_state(RESTORE_UNIT),
            "systemd": unit_res,
        }
        if args.json:
            print(json.dumps(out, indent=2))
        else:
            print("oma-use layout auto: OFF (saved snapshots kept; windows will not reopen on boot)")
            print(f"  config:  {out['config']}")
            print(f"  watch:   {out['watch_unit']}")
            print(f"  restore: {out['restore_unit']}")
        return 0

    # status
    last_p = layouts_dir() / f"{cfg.get('default_name', 'last')}.json"
    last_info = None
    if last_p.is_file():
        try:
            snap = json.loads(last_p.read_text(encoding="utf-8"))
            last_info = {
                "path": str(last_p),
                "capturedAt": snap.get("capturedAt"),
                "windows": count_snapshot_windows(snap),
                "workspaces": len(snap.get("workspaces") or []),
            }
        except Exception:
            pass
    out = {
        "auto": "on" if (cfg.get("auto_save") or cfg.get("auto_restore")) else "off",
        "auto_save": bool(cfg.get("auto_save", False)),
        "auto_restore": bool(cfg.get("auto_restore", False)),
        "config": str(config_path()),
        "watch_unit": unit_state(WATCH_UNIT),
        "restore_unit": unit_state(RESTORE_UNIT),
        "boot_marker": str(boot_marker_path()),
        "boot_marker_present": boot_marker_path().exists(),
        "last_snapshot": last_info,
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"oma-use layout auto: {out['auto'].upper()} (auto_save={out['auto_save']}, auto_restore={out['auto_restore']})")
        print(f"  config:  {out['config']}")
        print(f"  watch:   {out['watch_unit']}")
        print(f"  restore: {out['restore_unit']}")
        print(f"  booted:  marker={'present' if out['boot_marker_present'] else 'clear'} ({out['boot_marker']})")
        if last_info:
            print(f"  last:    {last_info['windows']} windows across {last_info['workspaces']} ws ({last_info['capturedAt']})")
        else:
            print("  last:    (none saved yet)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="oma-use layout", description="Save and restore Hyprland workspace & dwindle layouts")
    sub = p.add_subparsers(dest="subcmd", required=True)

    p_save = sub.add_parser("save", help="Save live desktop layout snapshot")
    p_save.add_argument("name", nargs="?", default=None, help="Snapshot name (default: last)")
    p_save.add_argument("--force", action="store_true", help="Allow overwriting a non-empty snapshot with an empty desktop")
    p_save.add_argument("--pin-file", default=None, help="JSON map of {addr|pid: {field: value}} session overrides")
    p_save.add_argument("--bg", nargs="?", const="default", default=None, help="Capture from oma-use bg session")
    p_save.add_argument("--json", action="store_true")
    p_save.set_defaults(func=cmd_save)

    p_rest = sub.add_parser("restore", help="Restore a saved layout snapshot")
    p_rest.add_argument("name", nargs="?", default=None, help="Snapshot name (default: last)")
    p_rest.add_argument("--dry-run", action="store_true", help="Print restore plan without launching windows")
    p_rest.add_argument("--once", action="store_true", help="Boot-service mode: run only if auto_restore=on and once per boot")
    p_rest.add_argument("--workspace", type=int, default=None, help="Restore only a single workspace ID")
    p_rest.add_argument("--bg", nargs="?", const="default", default=None, help="Restore inside oma-use bg session")
    p_rest.add_argument("--json", action="store_true")
    p_rest.set_defaults(func=cmd_restore)

    p_list = sub.add_parser("list", help="List saved layout snapshots")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="Inspect a saved layout snapshot")
    p_show.add_argument("name", nargs="?", default=None, help="Snapshot name (default: last)")
    p_show.add_argument("--json", action="store_true")
    p_show.set_defaults(func=cmd_show)

    p_auto = sub.add_parser("auto", help="Toggle automatic save + once-per-boot restore")
    p_auto.add_argument("action", choices=["on", "off", "status"])
    p_auto.add_argument("--json", action="store_true")
    p_auto.set_defaults(func=cmd_auto)

    p_watch = sub.add_parser("watch", help="Background Hyprland event watcher (run by systemd user service)")
    p_watch.set_defaults(func=cmd_watch)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
