#!/usr/bin/env python3
"""Unit tests for oma-use-arrange.py (DSL parser, balanced weights, resolution, atomic Hyprland planner)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
ARR_PATH = REPO_DIR / "lib" / "oma-use-arrange.py"
LAY_PATH = REPO_DIR / "lib" / "oma-use-layout.py"

spec_arr = importlib.util.spec_from_file_location("oma_use_arrange", ARR_PATH)
assert spec_arr and spec_arr.loader
arr = importlib.util.module_from_spec(spec_arr)
sys.modules["oma_use_arrange"] = arr
spec_arr.loader.exec_module(arr)

spec_lay = importlib.util.spec_from_file_location("oma_use_layout", LAY_PATH)
assert spec_lay and spec_lay.loader
lay = importlib.util.module_from_spec(spec_lay)
sys.modules["oma_use_layout"] = lay
spec_lay.loader.exec_module(lay)


def _client(addr: str, ws: int = 2, cls: str = "foot", title: str = "term", x: int = 0, y: int = 0, floating: bool = False):
    return {
        "address": addr,
        "workspace": {"id": ws, "name": str(ws)},
        "class": cls,
        "title": title,
        "initialTitle": title,
        "at": [x, y],
        "size": [800, 600],
        "floating": floating,
        "mapped": True,
        "hidden": False,
    }


class TestArrangeParser(unittest.TestCase):
    def test_four_equal_columns_with_stacks(self):
        tree = arr.parse_spec("0x1/0x2 | 0x3 | 0x4/0x5 | 0x6")
        self.assertIsInstance(tree, arr.SplitNode)
        self.assertEqual(tree.dir, "h")
        self.assertAlmostEqual(tree.ratio, 0.5, places=3)
        self.assertAlmostEqual(tree.first.ratio, 0.5, places=3)
        self.assertAlmostEqual(tree.second.ratio, 0.5, places=3)
        self.assertEqual(tree.first.first.dir, "v")
        self.assertEqual(tree.second.first.dir, "v")

    def test_three_equal_columns_get_thirds(self):
        tree = arr.parse_spec("0x1 | 0x2 | 0x3")
        self.assertEqual(tree.dir, "h")
        self.assertAlmostEqual(tree.ratio, 1.0 / 3.0, places=3)
        self.assertEqual(tree.second.dir, "h")
        self.assertAlmostEqual(tree.second.ratio, 0.5, places=3)

    def test_unbalanced_parenthesized_50_25_25(self):
        tree = arr.parse_spec("0x1 | (0x2 | 0x3)")
        self.assertEqual(tree.dir, "h")
        self.assertAlmostEqual(tree.ratio, 0.5, places=3)
        self.assertEqual(tree.second.dir, "h")
        self.assertAlmostEqual(tree.second.ratio, 0.5, places=3)

    def test_custom_weights_and_nested_groups(self):
        tree = arr.parse_spec("(0x1 | 0x2):1 / 0x3:2")
        self.assertEqual(tree.dir, "v")
        self.assertAlmostEqual(tree.ratio, 1.0 / 3.0, places=3)
        self.assertEqual(tree.first.dir, "h")
        self.assertAlmostEqual(tree.first.ratio, 0.5, places=3)

    def test_quoted_selectors_and_address_prefix(self):
        tree = arr.parse_spec('address:0xaa1 | "Soma Messages":2')
        leaves = arr.iter_leaves(tree)
        self.assertEqual([lf.token for lf in leaves], ["address:0xaa1", "Soma Messages"])
        self.assertAlmostEqual(tree.ratio, 1.0 / 3.0, places=3)

    def test_invalid_specs_raise_spec_error(self):
        for bad in ["", "0x1 |", "(0x1 | 0x2", "0x1:abc", "0x1:0"]:
            with self.assertRaises(arr.SpecError):
                arr.parse_spec(bad)


class TestArrangeResolutionAndPlanning(unittest.TestCase):
    def test_cross_workspace_move_and_four_column_plan(self):
        clients = [
            _client("0xa1", ws=2, title="Left Top", x=0, y=0),
            _client("0xa2", ws=2, title="Left Bot", x=0, y=700),
            _client("0xb1", ws=2, title="Mid", x=850, y=0),
            _client("0xc1", ws=2, title="Right Top", x=1700, y=0),
            _client("0xc2", ws=2, title="Right Bot", x=1700, y=700),
            _client("0xd1", ws=11, cls="messages", title="Soma Messages", floating=True),
        ]
        parsed = arr.parse_spec("0xa1/0xa2 | 0xb1 | 0xc1/0xc2 | 'Soma Messages'")
        tree, by_addr = arr.resolve_tree(parsed, clients, target_ws=2)
        ops = arr.plan_arrange_ops(tree, by_addr, target_ws=2, restore_focus="0xc1")

        lua_cmds = [lu for lu, _ in ops]
        # Floating window untoggled before parking
        self.assertTrue(any('float({ action = "toggle", window = "address:0xd1" })' in c for c in lua_cmds))
        # All 6 parked then restored to workspace 2
        parked = [c for c in lua_cmds if "special:oma-arrange" in c]
        placed = [c for c in lua_cmds if 'workspace = "2"' in c]
        self.assertEqual(len(parked), 6)
        self.assertEqual(len(placed), 6)
        # No non-50/50 splitratios needed for 4 equal columns
        self.assertFalse(any("splitratio" in c for c in lua_cmds))
        # Original focus restored as final op
        self.assertIn("0xc1", lua_cmds[-1])

    def test_three_column_plan_emits_splitratio(self):
        clients = [_client("0x1", ws=2), _client("0x2", ws=2), _client("0x3", ws=2)]
        parsed = arr.parse_spec("0x1 | 0x2 | 0x3")
        tree, by_addr = arr.resolve_tree(parsed, clients, target_ws=2)
        ops = arr.plan_arrange_ops(tree, by_addr, target_ws=2)
        lua_cmds = [lu for lu, _ in ops]
        self.assertTrue(any("splitratio exact 0.667" in c for c in lua_cmds))

    def test_unmentioned_window_fails_unless_append_rest_or_rest_token(self):
        clients = [_client("0x1", ws=2), _client("0x2", ws=2), _client("0x3", ws=2)]
        with self.assertRaises(arr.SpecError):
            arr.resolve_tree(arr.parse_spec("0x1 | 0x2"), clients, target_ws=2)

        tree_app, _ = arr.resolve_tree(arr.parse_spec("0x1 | 0x2"), clients, target_ws=2, append_rest=True)
        self.assertEqual({lf.addr for lf in arr.iter_leaves(tree_app)}, {"0x1", "0x2", "0x3"})

        tree_rest, _ = arr.resolve_tree(arr.parse_spec("rest | 0x3"), clients, target_ws=2)
        self.assertEqual({lf.addr for lf in arr.iter_leaves(tree_rest)}, {"0x1", "0x2", "0x3"})

    def test_duplicate_window_rejected(self):
        clients = [_client("0x1", ws=2), _client("0x2", ws=2)]
        with self.assertRaises(arr.SpecError):
            arr.resolve_tree(arr.parse_spec("0x1 | 0x1"), clients, target_ws=2)

    def test_tree_format_round_trip(self):
        wins = [
            {"address": "0x1", "at": [12, 38], "size": [1701, 1390]},
            {"address": "0x2", "at": [1727, 38], "size": [841, 1390]},
            {"address": "0x3", "at": [2582, 38], "size": [846, 1390]},
        ]
        extracted = lay.extract_dwindle_tree(wins)
        expr = arr.format_extracted_tree(extracted)
        self.assertEqual(expr, "0x1 | (0x2 | 0x3)")
        reparsed = arr.parse_spec(expr)
        self.assertAlmostEqual(reparsed.ratio, 0.5, places=3)
        self.assertAlmostEqual(reparsed.second.ratio, 0.5, places=3)


if __name__ == "__main__":
    unittest.main()
