#!/usr/bin/env python3
"""Unit tests for oma-use-layout.py (dwindle tree, replay, shutdown-storm guard, auto toggle, pidstate)."""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_DIR = Path(__file__).resolve().parent.parent
MOD_PATH = REPO_DIR / "lib" / "oma-use-layout.py"
SPEC = importlib.util.spec_from_file_location("oma_use_layout", MOD_PATH)
assert SPEC and SPEC.loader
lay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lay)


class TestDwindleTree(unittest.TestCase):
    def test_ws3_four_columns_two_stacks(self):
        # 4-column + 2-stack geometry on a 3440x1440 monitor at x=3440
        wins = [
            {"id": "col1", "at": [3452, 38], "size": [846, 1390], "class": "brave-browser"},
            {"id": "col2t", "at": [4312, 38], "size": [841, 688], "class": "foot"},
            {"id": "col2b", "at": [4312, 740], "size": [841, 688], "class": "foot"},
            {"id": "col3t", "at": [5167, 38], "size": [841, 688], "class": "foot"},
            {"id": "col3b", "at": [5167, 740], "size": [841, 688], "class": "foot"},
            {"id": "col4", "at": [6022, 38], "size": [846, 1390], "class": "foot"},
        ]
        tree = lay.extract_dwindle_tree(wins)
        assert tree is not None
        self.assertEqual(tree["type"], "split")
        self.assertEqual(tree["dir"], "h")
        self.assertAlmostEqual(tree["ratio"], 0.5, places=2)

        # Left half: col1 | (col2t / col2b)
        left = tree["first"]
        self.assertEqual(left["dir"], "h")
        self.assertEqual(left["first"]["window"]["id"], "col1")
        self.assertEqual(left["second"]["dir"], "v")
        self.assertEqual(left["second"]["first"]["window"]["id"], "col2t")
        self.assertEqual(left["second"]["second"]["window"]["id"], "col2b")

        # Right half: (col3t / col3b) | col4
        right = tree["second"]
        self.assertEqual(right["dir"], "h")
        self.assertEqual(right["first"]["dir"], "v")
        self.assertEqual(right["first"]["first"]["window"]["id"], "col3t")
        self.assertEqual(right["first"]["second"]["window"]["id"], "col3b")
        self.assertEqual(right["second"]["window"]["id"], "col4")

        leaves = [w["id"] for w in lay.iter_tree_leaves(tree)]
        self.assertEqual(leaves, ["col1", "col2t", "col2b", "col3t", "col3b", "col4"])

    def test_ws11_50_25_25_and_asymmetric_ratio(self):
        wins = [
            {"id": "left", "at": [12, 38], "size": [2000, 1390], "class": "discord"},
            {"id": "rt", "at": [2026, 38], "size": [1400, 400], "class": "brave"},
            {"id": "rb", "at": [2026, 452], "size": [1400, 976], "class": "files"},
        ]
        tree = lay.extract_dwindle_tree(wins)
        assert tree is not None
        self.assertEqual(tree["dir"], "h")
        self.assertGreater(tree["ratio"], 0.55)
        self.assertEqual(tree["first"]["window"]["id"], "left")
        self.assertEqual(tree["second"]["dir"], "v")
        self.assertLess(tree["second"]["ratio"], 0.35)


class FakeHyprBackend(lay.HyprBackend):
    def __init__(self):
        super().__init__()
        self.ops: list[tuple] = []
        self._clients: list[dict] = []
        self._next_id = 1

    def monitors(self):
        return [{"name": "HDMI-A-1", "width": 3440, "height": 1440, "x": 0, "y": 0, "scale": 1.0, "focused": True, "activeWorkspace": {"id": 3}}]

    def clients(self):
        return list(self._clients)

    def focus_workspace(self, ws_id: int) -> bool:
        self.ops.append(("ws", ws_id))
        return True

    def focus_monitor(self, mon: str) -> bool:
        self.ops.append(("mon", mon))
        return True

    def move_ws_to_monitor(self, ws_id: int, mon: str) -> bool:
        self.ops.append(("move_ws_mon", ws_id, mon))
        return True

    def focus_window(self, addr: str) -> bool:
        self.ops.append(("focus", addr))
        return True

    def preselect(self, direction: str) -> bool:
        self.ops.append(("preselect", direction))
        return True

    def set_splitratio(self, ratio_0_to_1: float) -> bool:
        self.ops.append(("splitratio", round(ratio_0_to_1, 2)))
        return True

    def spawn_fake(self, ws_id: int, cls: str):
        addr = f"0x{self._next_id:04x}"
        self._next_id += 1
        self._clients.append({"address": addr, "workspace": {"id": ws_id}, "class": cls})


class TestReplayAndGuards(unittest.TestCase):
    def test_dwindle_replay_issues_exact_preselect_and_splitratio(self):
        wins = [
            {"address": "0x1", "at": [0, 0], "size": [700, 1000], "class": "foot", "launch": {"kind": "terminal", "cmd": ["foot"]}},
            {"address": "0x2", "at": [710, 0], "size": [300, 495], "class": "foot", "launch": {"kind": "terminal", "cmd": ["foot"]}},
            {"address": "0x3", "at": [710, 505], "size": [300, 495], "class": "foot", "launch": {"kind": "terminal", "cmd": ["foot"]}},
        ]
        snap = {
            "monitors": [{"name": "HDMI-A-1", "activeWorkspace": 3, "focused": True}],
            "workspaces": [{"id": 3, "monitor": "HDMI-A-1", "tiledLayout": "dwindle", "tree": lay.extract_dwindle_tree(wins), "floating": []}],
        }
        fake = FakeHyprBackend()

        def fake_spawn(cmd, cwd=None, env=None):
            fake.spawn_fake(3, "foot")

        with mock.patch.object(lay, "_spawn_process", side_effect=fake_spawn):
            res = lay.restore_snapshot(snap, fake, timeout_sec=1.0)

        self.assertEqual(res["spawned"], 3)
        self.assertEqual(res["failed"], 0)
        # Must preselect 'r' for root H split, set splitratio ~0.70, then preselect 'd' for right V split
        self.assertIn(("preselect", "r"), fake.ops)
        self.assertIn(("preselect", "d"), fake.ops)
        ratios = [op[1] for op in fake.ops if op[0] == "splitratio"]
        self.assertTrue(any(0.65 <= r <= 0.75 for r in ratios), f"expected ~0.70 splitratio in {fake.ops}")

    def test_shutdown_storm_guard(self):
        g = lay.ShutdownGuard(storm_window_sec=2.5, drop_cooldown_sec=4.5)
        # 1. System stopping always blocked
        ok, why = g.evaluate(live_count=6, saved_count=6, now=100.0, system_stopping=True)
        self.assertFalse(ok)
        self.assertEqual(why, "system_stopping")

        # 2. Empty desktop never overwrites non-empty snapshot
        ok, why = g.evaluate(live_count=0, saved_count=6, now=100.0, system_stopping=False)
        self.assertFalse(ok)
        self.assertEqual(why, "empty_desktop_guard")

        # 3. Mass close storm (2+ closes within 2.5s) blocked
        g.record_close(100.0)
        g.record_close(100.4)
        ok, why = g.evaluate(live_count=4, saved_count=6, now=101.0, system_stopping=False)
        self.assertFalse(ok)
        self.assertIn("close_storm", why)

        # 4. Rapid drop >=50% within drop cooldown blocked
        g2 = lay.ShutdownGuard(storm_window_sec=2.5, drop_cooldown_sec=4.5)
        g2.record_close(200.0)
        ok, why = g2.evaluate(live_count=2, saved_count=6, now=203.0, system_stopping=False)
        self.assertFalse(ok)
        self.assertIn("rapid_window_drop", why)

        # 5. After settling past cooldown with non-empty windows, save is allowed
        ok, why = g2.evaluate(live_count=5, saved_count=6, now=210.0, system_stopping=False)
        self.assertTrue(ok)
        self.assertEqual(why, "ok")

    def test_save_empty_guard_and_prev_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"OMA_USE_LAYOUT_DIR": td}):
                snap6 = {"workspaces": [{"id": 3, "tree": {"type": "leaf", "window": {"class": "foot"}}, "floating": []}]}
                ok, p, _ = lay.save_named_snapshot("last", snap6)
                self.assertTrue(ok)
                self.assertTrue(p.is_file())

                # Empty snapshot refused
                empty_snap = {"workspaces": []}
                ok2, _, msg2 = lay.save_named_snapshot("last", empty_snap)
                self.assertFalse(ok2)
                self.assertIn("refused", msg2)

                # Non-empty update rotates last -> prev
                snap2 = {"workspaces": [{"id": 3, "tree": {"type": "leaf", "window": {"class": "brave"}}, "floating": []}]}
                ok3, _, _ = lay.save_named_snapshot("last", snap2)
                self.assertTrue(ok3)
                prev_p = Path(td) / "prev.json"
                self.assertTrue(prev_p.is_file())
                prev_data = json.loads(prev_p.read_text())
                self.assertEqual(prev_data["workspaces"][0]["tree"]["window"]["class"], "foot")

    def test_auto_toggle_and_per_boot_once_guard(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "layout.json"
            lay_d = Path(td) / "layouts"
            sys_d = Path(td) / "systemd"
            mark_p = Path(td) / "boot-marker"
            env = {
                "OMA_USE_LAYOUT_CONFIG": str(cfg_p),
                "OMA_USE_LAYOUT_DIR": str(lay_d),
                "OMA_USE_SYSTEMD_USER_DIR": str(sys_d),
                "OMA_USE_LAYOUT_BOOT_MARKER": str(mark_p),
                "OMA_USE_SKIP_SYSTEMCTL": "1",
            }
            with mock.patch.dict(os.environ, env):
                # Default is off -> restore --once does nothing and does NOT write marker
                rc = lay.main(["restore", "--once", "--json"])
                self.assertEqual(rc, 0)
                self.assertFalse(mark_p.exists())

                # Toggle ON -> writes config + both systemd user units
                rc = lay.main(["auto", "on", "--json"])
                self.assertEqual(rc, 0)
                cfg = json.loads(cfg_p.read_text())
                self.assertTrue(cfg["auto_save"])
                self.assertTrue(cfg["auto_restore"])
                self.assertTrue((sys_d / lay.WATCH_UNIT).is_file())
                self.assertTrue((sys_d / lay.RESTORE_UNIT).is_file())
                self.assertIn("KillMode=process", (sys_d / lay.RESTORE_UNIT).read_text())

                # Save a dummy layout and test --once creates marker & skips second run
                lay.save_named_snapshot("last", {"monitors": [], "workspaces": []})
                fake = FakeHyprBackend()
                with mock.patch.object(lay, "HyprBackend", return_value=fake), \
                     mock.patch.object(lay, "restore_snapshot", return_value={"restored": True, "workspaces": 0, "spawned": 0, "failed": 0}) as m_rest:
                    self.assertEqual(lay.main(["restore", "--once", "--json"]), 0)
                    self.assertTrue(mark_p.exists())
                    self.assertEqual(m_rest.call_count, 1)

                    # Second run in same boot MUST skip
                    self.assertEqual(lay.main(["restore", "--once", "--json"]), 0)
                    self.assertEqual(m_rest.call_count, 1)

                # Toggle OFF -> disables auto_restore cleanly
                self.assertEqual(lay.main(["auto", "off", "--json"]), 0)
                cfg2 = json.loads(cfg_p.read_text())
                self.assertFalse(cfg2["auto_save"])
                self.assertFalse(cfg2["auto_restore"])

    def test_terminal_app_pid_state_and_secret_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            live_pid = os.getpid()
            dead_pid = 99999992
            (sd / f"pid-{live_pid}.json").write_text(json.dumps({
                "pid": live_pid,
                "host": "workstation",
                "sessionId": "s12345678",
                "cwd": "/home/user/Projects",
                "api_token": "never-read-this",
            }))
            (sd / f"pid-{dead_pid}.json").write_text(json.dumps({
                "pid": dead_pid, "host": "workstation", "sessionId": "sdead", "cwd": "/tmp"
            }))

            self.assertIsNone(
                lay.read_app_pid_state(dead_pid, sd, fields=["host", "sessionId"], alive_fn=lambda p: p == live_pid)
            )
            st = lay.read_app_pid_state(
                live_pid, sd, fields=["host", "sessionId", "api_token"], alive_fn=lambda p: p == live_pid
            )
            assert st is not None
            self.assertEqual(st["sessionId"], "s12345678")
            self.assertNotIn("api_token", st)

            # Resolve launch spec picks up host + sessionId from configured terminal_apps rule
            rule = {
                "name": "my-tui",
                "match_cmdline": ["my-cli/src/main.tsx"],
                "match_basename": ["my-tui"],
                "exec": "my-tui",
                "shell_wrap": True,
                "state_dir": str(sd),
                "state_file_pattern": "pid-{pid}.json",
                "cwd_field": "cwd",
                "cwd_flags": ["-C", "--dir"],
                "args": [
                    {"field": "host", "flag": "--host", "parse_flags": ["--host"]},
                    {"field": "sessionId", "flag": "--resume", "parse_flags": ["-r", "--resume"]},
                ],
            }
            client = {"address": "0xabc", "class": "foot", "initialClass": "foot", "title": "user@host:~", "pid": 100}
            ptree = {
                "pid": 100, "comm": "foot", "cmdline": ["foot"], "cwd": "/home/user",
                "children": [{
                    "pid": 101, "comm": "bash", "cmdline": ["/bin/bash"], "cwd": "/home/user",
                    "children": [{
                        "pid": live_pid, "comm": "bun",
                        "cmdline": ["bun", "/home/user/Projects/my-cli/src/main.tsx"],
                        "cwd": "/home/user",
                    }],
                }],
            }
            spec = lay.resolve_launch_spec(client, ptree, {}, {}, terminal_apps=[rule])
            self.assertEqual(spec["kind"], "terminal-app")
            self.assertEqual(spec["meta"]["app"], "my-tui")
            self.assertEqual(spec["meta"]["host"], "workstation")
            self.assertEqual(spec["meta"]["sessionId"], "s12345678")
            joined = " ".join(spec["cmd"])
            self.assertIn("--host workstation", joined)
            self.assertIn("--resume s12345678", joined)

            # Stale prune removes dead pid file only
            removed = lay.prune_stale_pid_states(sd, alive_fn=lambda p: p == live_pid)
            self.assertEqual(removed, 1)
            self.assertFalse((sd / f"pid-{dead_pid}.json").exists())
            self.assertTrue((sd / f"pid-{live_pid}.json").exists())

            # Secret redaction never leaks tokens/passwords
            clean = lay.sanitize_cmdline(["app", "--api-key", "sk-123", "--token=xyz", "--safe", "ok"])
            self.assertEqual(clean, ["app", "--api-key", "<REDACTED>", "--token=<REDACTED>", "--safe", "ok"])

    def test_service_readiness_wait_restore_after_units_and_lock(self):
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td) / "services"
            sdir.mkdir()
            (sdir / "svc-workstation.json").write_text(json.dumps({
                "id": "workstation",
                "url": "http://127.0.0.1:8080",
                "key": "do-not-read-me",
            }))
            snap = {
                "workspaces": [{
                    "id": 3,
                    "tree": {
                        "type": "leaf",
                        "window": {
                            "class": "foot",
                            "launch": {"kind": "terminal-app", "meta": {"app": "my-tui", "host": "workstation", "sessionId": "s1"}},
                        },
                    },
                    "floating": [],
                }]
            }
            wait_cfg = {
                "timeout_sec": 5.0,
                "poll_sec": 0.01,
                "when_app": "my-tui",
                "endpoint_sources": [{
                    "dir_env": "TEST_SERVICES_DIR",
                    "id_field": "id",
                    "url_field": "url",
                    "health_path": "/health",
                    "match_meta_field": "host",
                }],
            }
            calls = []

            def fake_probe(url: str) -> bool:
                calls.append(url)
                return len(calls) >= 3

            with mock.patch.dict(os.environ, {"TEST_SERVICES_DIR": str(sdir)}):
                res = lay.wait_for_services_ready(snap, wait_cfg, probe_fn=fake_probe)
            self.assertTrue(res["checked"])
            self.assertEqual(res["ready"], ["workstation"])
            self.assertEqual(res["pending"], [])
            self.assertEqual(calls, ["http://127.0.0.1:8080/health"] * 3)

            # Static URLs mode also works without endpoint_sources
            static_calls = []
            res_static = lay.wait_for_services_ready(
                snap,
                ["http://127.0.0.1:9000/ready"],
                timeout_sec=1.0,
                poll_sec=0.01,
                probe_fn=lambda u: (static_calls.append(u) or True),
            )
            self.assertTrue(res_static["checked"])
            self.assertEqual(static_calls, ["http://127.0.0.1:9000/ready"])

            # Configurable restore_after_units appends valid units only
            sys_d = Path(td) / "systemd"
            with mock.patch.dict(os.environ, {"OMA_USE_SYSTEMD_USER_DIR": str(sys_d), "OMA_USE_SKIP_SYSTEMCTL": "1"}):
                lay.install_systemd_units(enable=True, cfg={"restore_after_units": ["my-daemon.service", "bad unit\ninject"]})
                unit_txt = (sys_d / lay.RESTORE_UNIT).read_text()
                self.assertIn("my-daemon.service", unit_txt)
                self.assertNotIn("inject", unit_txt)

            # Restore lock prevents watcher from overwriting last.json during boot restore
            lock_p = Path(td) / "restoring.lock"
            with mock.patch.dict(os.environ, {"OMA_USE_LAYOUT_RESTORE_LOCK": str(lock_p)}):
                self.assertFalse(lay.is_restore_in_progress())
                lock_p.write_text("pid=123\n")
                self.assertTrue(lay.is_restore_in_progress())
                lock_p.unlink()
                self.assertFalse(lay.is_restore_in_progress())


def _snss_cmd(cmd_id: int, payload: bytes) -> bytes:
    return struct.pack("<HB", len(payload) + 1, cmd_id) + payload


def _snss_nav_pickle(tab_id: int, nav_idx: int, url: str, title: str) -> bytes:
    u = url.encode("utf-8")
    u_pad = b"\x00" * (((len(u) + 3) & ~3) - len(u))
    t = title.encode("utf-16le")
    t_pad = b"\x00" * (((len(t) + 3) & ~3) - len(t))
    body = (
        struct.pack("<iiI", tab_id, nav_idx, len(u))
        + u
        + u_pad
        + struct.pack("<I", len(title))
        + t
        + t_pad
    )
    return struct.pack("<I", len(body)) + body


class TestBrowserSnss(unittest.TestCase):
    def test_snss_multi_window_multi_tab_closed_and_secret_stripping(self):
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "Session_13400000000000000"
            chunks = [b"SNSS" + struct.pack("<I", 3)]
            # Window 10 (normal): 2 tabs, tab 2 active, secret query param stripped
            chunks.append(_snss_cmd(9, struct.pack("<ii", 10, 0)))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 10, 101)))
            chunks.append(_snss_cmd(2, struct.pack("<ii", 101, 0)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(101, 0, "https://example.com/a?foo=1&access_token=SECRET&code=XYZ", "Alpha")))
            chunks.append(_snss_cmd(7, struct.pack("<ii", 101, 0)))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 10, 102)))
            chunks.append(_snss_cmd(2, struct.pack("<ii", 102, 1)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(102, 0, "https://news.ycombinator.com/", "Hacker News")))
            chunks.append(_snss_cmd(7, struct.pack("<ii", 102, 0)))
            chunks.append(_snss_cmd(8, struct.pack("<ii", 10, 1)))  # active tab = Hacker News

            # Window 20 (normal): 2 tabs, one gets closed, leaving 1 tab
            chunks.append(_snss_cmd(9, struct.pack("<ii", 20, 0)))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 20, 201)))
            chunks.append(_snss_cmd(2, struct.pack("<ii", 201, 0)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(201, 0, "https://github.com/0xkaitou/oma-use", "oma-use")))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 20, 202)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(202, 0, "https://closed.example/", "Closed")))
            chunks.append(_snss_cmd(16, struct.pack("<iq", 202, 123456)))  # close tab 202

            # Window 30 (closed window) -> must not appear
            chunks.append(_snss_cmd(9, struct.pack("<ii", 30, 0)))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 30, 301)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(301, 0, "https://gone.example/", "Gone")))
            chunks.append(_snss_cmd(17, struct.pack("<iq", 30, 123457)))

            # Window 40 (PWA app window type=2) -> parsed with type=2 so load_chromium_session_windows skips it
            chunks.append(_snss_cmd(9, struct.pack("<ii", 40, 2)))
            chunks.append(_snss_cmd(0, struct.pack("<ii", 40, 401)))
            chunks.append(_snss_cmd(6, _snss_nav_pickle(401, 0, "https://discord.com/channels/@me", "Discord")))

            sf.write_bytes(b"".join(chunks))
            parsed = lay.parse_snss_session_file(sf)
            normal = [w for w in parsed if w["type"] == 0]
            self.assertEqual(len(normal), 2)
            w10 = next(w for w in normal if w["window_id"] == 10)
            w20 = next(w for w in normal if w["window_id"] == 20)
            self.assertEqual(w10["active_title"], "Hacker News")
            self.assertEqual(w10["urls"], ["https://example.com/a?foo=1", "https://news.ycombinator.com/"])
            self.assertEqual(w20["urls"], ["https://github.com/0xkaitou/oma-use"])

            # Match to Hyprland clients with unread badge + suffix + fallback
            clients = [
                {"address": "0xaa", "title": "(3) Hacker News - Brave"},
                {"address": "0xbb", "title": "Something Newer - Brave"},
            ]
            matched = lay.match_browser_windows_to_snss(clients, normal)
            self.assertEqual(matched["0xaa"]["window_id"], 10)
            self.assertEqual(matched["0xbb"]["window_id"], 20)

            # Launch spec includes --new-window and sanitized URLs (no first_cmd override)
            spec = lay.resolve_launch_spec(
                {"address": "0xaa", "class": "brave-browser", "initialClass": "brave-browser", "title": "(3) Hacker News - Brave"},
                {"pid": 50, "cmdline": ["brave", "--profile-directory=Profile 2"]},
                {},
                {},
                browser_session_match=matched["0xaa"],
            )
            self.assertEqual(spec["kind"], "browser")
            self.assertNotIn("first_cmd", spec)
            self.assertEqual(
                spec["cmd"],
                ["brave", "--profile-directory=Profile 2", "--new-window", "https://example.com/a?foo=1", "https://news.ycombinator.com/"],
            )

    def test_snss_graceful_on_malformed_or_missing(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "Session_bad"
            bad.write_bytes(b"NOT_SNSS_GARBAGE")
            self.assertEqual(lay.parse_snss_session_file(bad), [])
            trunc = Path(td) / "Session_trunc"
            trunc.write_bytes(b"SNSS\x03\x00\x00\x00\xff\x00\x06")
            self.assertEqual(lay.parse_snss_session_file(trunc), [])
            self.assertEqual(lay.parse_snss_session_file(Path(td) / "missing"), [])

            # Verify Chromium space-joined single-element /proc/pid/cmdline is parsed cleanly
            udd, prof, custom = lay.parse_browser_profile_from_cmdline(
                "chromium",
                ["/usr/lib/chromium/chromium --ozone-platform=wayland --user-data-dir=/tmp/myprof --profile-directory=Work --new-window"],
            )
            self.assertEqual(udd, Path("/tmp/myprof"))
            self.assertEqual(prof, "Work")
            self.assertTrue(custom)

            # Internal schemes filtered out; secret params stripped
            self.assertIsNone(lay.sanitize_url("chrome://newtab/"))
            self.assertIsNone(lay.sanitize_url("brave://settings"))
            self.assertIsNone(lay.sanitize_url("about:blank"))
            self.assertEqual(
                lay.sanitize_url("https://app.test/cb?tab=2&token=abc&api_key=xyz&ok=yes"),
                "https://app.test/cb?tab=2&ok=yes",
            )

    def test_sway_bg_browser_isolation_blocks_live_singleton_leak(self):
        with tempfile.TemporaryDirectory() as td:
            bg_base = Path(td) / "bg"
            sess_dir = bg_base / "sessions" / "iso"
            sess_dir.mkdir(parents=True)
            (sess_dir / "env").write_text(
                "BG_RT_DIR=/tmp/bg-rt\nBG_WAYLAND_DISPLAY=wayland-bg\nBG_SWAYSOCK=/tmp/bg-sway.sock\n"
            )
            fake_home = Path(td) / "home"
            fake_home.mkdir()
            with mock.patch.dict(
                os.environ,
                {
                    "OMA_USE_BG_STATE_DIR": str(bg_base),
                    "HYPRLAND_INSTANCE_SIGNATURE": "live-sig-must-be-stripped",
                    "DISPLAY": ":99-live",
                },
            ):
                be = lay.SwayBgBackend("iso")
                # Must strip live Hyprland/X11 env vars
                self.assertNotIn("HYPRLAND_INSTANCE_SIGNATURE", be.env)
                self.assertNotIn("DISPLAY", be.env)
                self.assertEqual(be.env["WAYLAND_DISPLAY"], "wayland-bg")

                # Missing --user-data-dir gets isolated profile injected
                c1 = be.isolate_browser_cmd(["chromium", "--new-window", "https://example.com"], home=fake_home)
                self.assertTrue(any(a.startswith(f"--user-data-dir={sess_dir}/chromium-profile") for a in c1), c1)
                self.assertIn("--ozone-platform=wayland", c1)

                # Explicit live ~/.config/chromium path gets rewritten to isolated bg profile
                c2 = be.isolate_browser_cmd(
                    ["brave", f"--user-data-dir={fake_home}/.config/BraveSoftware/Brave-Browser", "--new-window"],
                    home=fake_home,
                )
                self.assertTrue(any(a == f"--user-data-dir={sess_dir}/chromium-profile" for a in c2), c2)

                # Custom isolated temp --user-data-dir is preserved
                c3 = be.isolate_browser_cmd(["chromium", f"--user-data-dir={td}/custom", "--new-window"], home=fake_home)
                self.assertIn(f"--user-data-dir={td}/custom", c3)


if __name__ == "__main__":
    unittest.main()
