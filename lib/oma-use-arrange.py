#!/usr/bin/env python3
"""Declarative 1-shot Hyprland dwindle layout arranger and tree formatter for oma-use.

Syntax examples:
  oma-use arrange --workspace 2 "0xA/0xB | 0xC | 0xD/0xE | 0xF"
  oma-use arrange "0xA:2 | 0xB:1"
  oma-use arrange "(0xA | 0xB) / 0xC"
  oma-use arrange --append-rest "0xA | 'Soma Messages'"
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STAGE_WORKSPACE = "special:oma-arrange"


def _load_layout_module():
    mod_path = Path(__file__).resolve().parent / "oma-use-layout.py"
    spec = importlib.util.spec_from_file_location("oma_use_layout_mod", mod_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"Could not load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------- DSL AST & Recursive-Descent Parser ----------


@dataclass
class LeafNode:
    token: str
    weight: float = 1.0
    addr: str | None = None


@dataclass
class SplitNode:
    dir: str  # "h" (left|right) or "v" (top/bottom)
    ratio: float  # 0..1 fraction for `first`
    first: Node
    second: Node
    weight: float = 1.0


Node = LeafNode | SplitNode


class SpecError(ValueError):
    pass


_TOKEN_RE = re.compile(
    r"""
    \s*(?:
        (?P<LPAREN>\()
      | (?P<RPAREN>\))
      | (?P<PIPE>\|)
      | (?P<SLASH>/)
      | (?P<COLON>:)
      | (?P<QUOTED>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
      | (?P<WORD>[^\s()|/:]+)
    )
    """,
    re.VERBOSE,
)


def tokenize_spec(spec: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    n = len(spec)
    while pos < n:
        if spec[pos].isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(spec, pos)
        if not m:
            raise SpecError(f"Unexpected character at position {pos}: {spec[pos:]!r}")
        kind = m.lastgroup
        assert kind is not None
        val = m.group(kind)
        if kind == "QUOTED":
            quote = val[0]
            inner = val[1:-1].replace(f"\\{quote}", quote).replace("\\\\", "\\")
            tokens.append(("WORD", inner))
        else:
            tokens.append((kind, val))
        pos = m.end()
    return tokens


def _build_balanced(items: list[Node], split_dir: str) -> Node:
    if not items:
        raise SpecError("Empty group in layout spec")
    if len(items) == 1:
        return items[0]
    mid = len(items) // 2
    left_items = items[:mid]
    right_items = items[mid:]
    left = _build_balanced(left_items, split_dir)
    right = _build_balanced(right_items, split_dir)
    w_left = sum(max(0.01, n.weight) for n in left_items)
    w_right = sum(max(0.01, n.weight) for n in right_items)
    ratio = w_left / (w_left + w_right)
    return SplitNode(dir=split_dir, ratio=ratio, first=left, second=right, weight=w_left + w_right)


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def consume(self, expected: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise SpecError(f"Unexpected end of layout spec (expected {expected or 'token'})")
        if expected is not None and tok[0] != expected:
            raise SpecError(f"Expected {expected}, got {tok[1]!r}")
        self.pos += 1
        return tok

    def parse(self) -> Node:
        if not self.tokens:
            raise SpecError("Layout spec is empty")
        node = self.parse_expr()
        if self.peek() is not None:
            raise SpecError(f"Unexpected trailing token {self.peek()[1]!r}")
        return node

    def parse_expr(self) -> Node:
        cols = [self.parse_col()]
        while (tok := self.peek()) is not None and tok[0] == "PIPE":
            self.consume("PIPE")
            cols.append(self.parse_col())
        return _build_balanced(cols, "h")

    def parse_col(self) -> Node:
        rows = [self.parse_item()]
        while (tok := self.peek()) is not None and tok[0] == "SLASH":
            self.consume("SLASH")
            rows.append(self.parse_item())
        node = _build_balanced(rows, "v")
        # A vertical stack `A/B` has default horizontal column weight 1.0 unless wrapped as `(A/B):w`.
        if len(rows) > 1:
            node.weight = 1.0
        return node

    def parse_item(self) -> Node:
        tok = self.peek()
        if tok is None:
            raise SpecError("Expected window selector or '('")
        if tok[0] == "LPAREN":
            self.consume("LPAREN")
            node = self.parse_expr()
            self.consume("RPAREN")
            node.weight = 1.0
        elif tok[0] == "WORD":
            _, word = self.consume("WORD")
            # Support `address:0x1234` without mistaking `:` for a weight separator.
            if word.lower() == "address" and self.peek() is not None and self.peek()[0] == "COLON":
                self.consume("COLON")
                _, addr_val = self.consume("WORD")
                word = f"address:{addr_val}"
            node = LeafNode(token=word)
        else:
            raise SpecError(f"Expected window selector or '(', got {tok[1]!r}")

        if (nxt := self.peek()) is not None and nxt[0] == "COLON":
            self.consume("COLON")
            _, w_str = self.consume("WORD")
            try:
                weight = float(w_str)
            except ValueError as exc:
                raise SpecError(f"Invalid weight {w_str!r} after ':'") from exc
            if not (0.01 <= weight <= 1000.0):
                raise SpecError(f"Weight must be between 0.01 and 1000, got {weight}")
            node.weight = weight
        return node


def parse_spec(spec: str) -> Node:
    return _Parser(tokenize_spec(spec)).parse()


def iter_leaves(node: Node) -> list[LeafNode]:
    if isinstance(node, LeafNode):
        return [node]
    return iter_leaves(node.first) + iter_leaves(node.second)


def first_leaf_addr(node: Node) -> str:
    if isinstance(node, LeafNode):
        assert node.addr is not None
        return node.addr
    return first_leaf_addr(node.first)


def format_node(node: Node) -> str:
    if isinstance(node, LeafNode):
        return node.addr or node.token
    sep = " | " if node.dir == "h" else " / "
    left = format_node(node.first)
    right = format_node(node.second)
    if isinstance(node.first, SplitNode) and node.first.dir != node.dir:
        left = f"({left})"
    if isinstance(node.second, SplitNode) and node.second.dir != node.dir:
        right = f"({right})"
    if abs(node.ratio - 0.5) > 0.03:
        pct_l = round(node.ratio * 100)
        pct_r = 100 - pct_l
        return f"({left}:{pct_l}{sep}{right}:{pct_r})"
    return f"{left}{sep}{right}"


def format_extracted_tree(tree: dict[str, Any] | None, *, include_ratios: bool = True) -> str:
    """Format an `extract_dwindle_tree()` dict in the exact `oma-use arrange` DSL."""
    if tree is None:
        return ""
    if tree.get("type") == "leaf":
        win = tree.get("window") or {}
        return str(win.get("address") or win.get("id") or "?")
    split_dir = tree.get("dir", "h")
    ratio = float(tree.get("ratio", 0.5))
    sep = " | " if split_dir == "h" else " / "
    first = tree["first"]
    second = tree["second"]
    left = format_extracted_tree(first, include_ratios=include_ratios)
    right = format_extracted_tree(second, include_ratios=include_ratios)
    if first.get("type") == "split" and (
        first.get("dir") != split_dir or second.get("type") == "leaf"
    ):
        left = f"({left})"
    if second.get("type") == "split" and (
        second.get("dir") != split_dir or first.get("type") == "leaf"
    ):
        right = f"({right})"
    if include_ratios and abs(ratio - 0.5) > 0.04:
        pct_l = round(ratio * 100)
        pct_r = 100 - pct_l
        return f"({left}:{pct_l}{sep}{right}:{pct_r})"
    return f"{left}{sep}{right}"


# ---------- Window Resolution & Tree Expansion ----------


def normalize_addr(raw: str) -> str | None:
    s = raw.strip()
    if s.lower().startswith("address:"):
        s = s[8:]
    if re.fullmatch(r"0x[0-9a-fA-F]+", s):
        return s.lower()
    return None


def resolve_window(token: str, clients: list[dict[str, Any]], target_ws: int) -> dict[str, Any]:
    addr = normalize_addr(token)
    if addr is not None:
        for c in clients:
            if str(c.get("address", "")).lower() == addr:
                return c
        raise SpecError(f"Window not found: {token}")

    q = token.strip().lower()
    if not q:
        raise SpecError("Empty window selector")

    exact = [
        c
        for c in clients
        if (c.get("class") or "").lower() == q or (c.get("title") or "").lower() == q
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        on_ws = [c for c in exact if (c.get("workspace") or {}).get("id") == target_ws]
        if len(on_ws) == 1:
            return on_ws[0]
        desc = ", ".join(f"{c.get('address')} ({c.get('class')}: {c.get('title')!r})" for c in exact[:5])
        raise SpecError(f"Ambiguous window selector {token!r}; matches: {desc}")

    sub = [
        c
        for c in clients
        if q in (c.get("class") or "").lower()
        or q in (c.get("title") or "").lower()
        or q in (c.get("initialTitle") or "").lower()
    ]
    if len(sub) == 1:
        return sub[0]
    if len(sub) > 1:
        on_ws = [c for c in sub if (c.get("workspace") or {}).get("id") == target_ws]
        if len(on_ws) == 1:
            return on_ws[0]
        desc = ", ".join(f"{c.get('address')} ({c.get('class')}: {c.get('title')!r})" for c in sub[:5])
        raise SpecError(f"Ambiguous window selector {token!r}; matches: {desc}")

    raise SpecError(f"No live window matches {token!r}")


def _replace_rest_node(node: Node, rest_nodes: list[LeafNode]) -> Node | None:
    if isinstance(node, LeafNode):
        if node.token.lower() in ("rest", "*"):
            if not rest_nodes:
                return None
            built = _build_balanced(list(rest_nodes), "v")
            built.weight = node.weight
            return built
        return node
    new_first = _replace_rest_node(node.first, rest_nodes)
    new_second = _replace_rest_node(node.second, rest_nodes)
    if new_first is None and new_second is None:
        return None
    if new_first is None:
        return new_second
    if new_second is None:
        return new_first
    return SplitNode(dir=node.dir, ratio=node.ratio, first=new_first, second=new_second, weight=node.weight)


def resolve_tree(
    tree: Node,
    clients: list[dict[str, Any]],
    target_ws: int,
    *,
    append_rest: bool = False,
) -> tuple[Node, dict[str, dict[str, Any]]]:
    """Resolve every selector to an exact address and check workspace completeness."""
    leaves = iter_leaves(tree)
    has_rest_placeholder = any(lf.token.lower() in ("rest", "*") for lf in leaves)
    seen: set[str] = set()
    by_addr: dict[str, dict[str, Any]] = {}

    for lf in leaves:
        if lf.token.lower() in ("rest", "*"):
            continue
        win = resolve_window(lf.token, clients, target_ws)
        addr = str(win["address"])
        if addr in seen:
            raise SpecError(f"Duplicate window in layout spec: {addr} ({win.get('title')!r})")
        seen.add(addr)
        lf.addr = addr
        by_addr[addr] = win

    # Find tiled windows already on target_ws that were not explicitly named.
    ws_tiled = [
        c
        for c in clients
        if (c.get("workspace") or {}).get("id") == target_ws
        and not c.get("floating", False)
        and c.get("mapped", True)
        and not c.get("hidden", False)
    ]
    ws_tiled.sort(key=lambda c: ((c.get("at") or [0, 0])[0], (c.get("at") or [0, 0])[1]))
    unmentioned = [c for c in ws_tiled if str(c["address"]) not in seen]

    if unmentioned:
        if has_rest_placeholder:
            rest_leaves: list[LeafNode] = []
            for c in unmentioned:
                addr = str(c["address"])
                seen.add(addr)
                by_addr[addr] = c
                rest_leaves.append(LeafNode(token=addr, addr=addr))
            replaced = _replace_rest_node(tree, rest_leaves)
            assert replaced is not None
            tree = replaced
        elif append_rest:
            rest_leaves = []
            for c in unmentioned:
                addr = str(c["address"])
                seen.add(addr)
                by_addr[addr] = c
                rest_leaves.append(LeafNode(token=addr, addr=addr))
            rest_col = _build_balanced(rest_leaves, "v")
            tree = _build_balanced([tree, rest_col], "h")
        else:
            desc = "\n".join(
                f"  {c.get('address')}  {c.get('class')}  {c.get('title')!r}" for c in unmentioned
            )
            raise SpecError(
                f"Workspace {target_ws} has {len(unmentioned)} unmentioned tiled window(s):\n{desc}\n"
                "Include them in the spec, use `rest`, or pass --append-rest."
            )
    elif has_rest_placeholder:
        replaced = _replace_rest_node(tree, [])
        if replaced is None:
            raise SpecError("No windows to arrange")
        tree = replaced

    return tree, by_addr


# ---------- Atomic Hyprland Batch Planner ----------


def plan_arrange_ops(
    tree: Node,
    by_addr: dict[str, dict[str, Any]],
    target_ws: int,
    *,
    restore_focus: str | None = None,
) -> list[tuple[str, str]]:
    """Compile target dwindle tree into a single atomic list of (lua_cmd, legacy_cmd) pairs."""
    ops: list[tuple[str, str]] = []
    all_addrs = [lf.addr for lf in iter_leaves(tree) if lf.addr is not None]

    # 1. Park every participating window cleanly in invisible staging workspace (untiling floats first).
    for addr in all_addrs:
        win = by_addr[addr]
        if win.get("floating", False):
            ops.append((
                f'hl.dsp.window.float({{ action = "toggle", window = "address:{addr}" }})',
                f"togglefloating address:{addr}",
            ))
        ops.append((
            f'hl.dsp.window.move({{ workspace = "{STAGE_WORKSPACE}", follow = false, window = "address:{addr}" }})',
            f"movetoworkspacesilent {STAGE_WORKSPACE},address:{addr}",
        ))

    # 2. Place root anchor on now-empty target workspace.
    root_anchor = first_leaf_addr(tree)
    ops.append((
        f'hl.dsp.window.move({{ workspace = "{target_ws}", follow = false, window = "address:{root_anchor}" }})',
        f"movetoworkspacesilent {target_ws},address:{root_anchor}",
    ))

    # 3. Recursively split & size every internal node BEFORE recursing into its children so
    #    `splitratio exact` always adjusts the exact split node just created.
    def emit(node: Node, anchor: str) -> None:
        if isinstance(node, LeafNode):
            return
        second_anchor = first_leaf_addr(node.second)
        presel = "r" if node.dir == "h" else "d"
        ops.append((
            f'hl.dsp.focus({{ window = "address:{anchor}" }})',
            f"focuswindow address:{anchor}",
        ))
        ops.append((
            f'hl.dsp.layout("preselect {presel}")',
            f"layoutmsg preselect {presel}",
        ))
        ops.append((
            f'hl.dsp.window.move({{ workspace = "{target_ws}", follow = false, window = "address:{second_anchor}" }})',
            f"movetoworkspacesilent {target_ws},address:{second_anchor}",
        ))
        if abs(node.ratio - 0.5) > 0.005:
            hypr_ratio = round(max(0.1, min(1.9, node.ratio * 2.0)), 3)
            ops.append((
                f'hl.dsp.focus({{ window = "address:{anchor}" }})',
                f"focuswindow address:{anchor}",
            ))
            ops.append((
                f'hl.dsp.layout("splitratio exact {hypr_ratio}")',
                f"splitratio exact {hypr_ratio}",
            ))
        emit(node.first, anchor)
        emit(node.second, second_anchor)

    emit(tree, root_anchor)

    # 4. Restore focus cleanly at the end of the same compositor frame.
    if restore_focus:
        ops.append((
            f'hl.dsp.focus({{ window = "address:{restore_focus}" }})',
            f"focuswindow address:{restore_focus}",
        ))

    return ops


def _recover_staged(backend: Any, target_ws: int) -> None:
    """Safety net: if batch execution fails partway, pull any windows out of staging workspace."""
    try:
        clients = backend.clients()
    except Exception:
        return
    for c in clients:
        ws_name = str((c.get("workspace") or {}).get("name") or "")
        if ws_name == STAGE_WORKSPACE:
            backend.move_window_to_ws_silent(target_ws, str(c["address"]))


# ---------- CLI Entrypoints ----------


def cmd_tree(args: argparse.Namespace) -> int:
    lay = _load_layout_module()
    if args.from_stdin:
        raw = sys.stdin.read().strip()
        clients = json.loads(raw) if raw else []
        ws_ids = sorted({
            int((c.get("workspace") or {}).get("id", c.get("workspace_id", -1)) if isinstance(c.get("workspace"), dict) else c.get("workspace", -1))
            for c in clients
            if (int((c.get("workspace") or {}).get("id", -1)) if isinstance(c.get("workspace"), dict) else int(c.get("workspace", -1))) > 0
        })
        target_ids = ws_ids
    else:
        backend = lay.HyprBackend()
        clients = backend.clients()
        monitors = backend.monitors()
        active_ws = backend.activeworkspace()
        active_ws_id = int(active_ws.get("id", 1))
        visible_ws_ids = {
            int((m.get("activeWorkspace") or {}).get("id", -1)) for m in monitors
        }

        ws_arg = args.workspace
        if ws_arg == "active":
            target_ids = [active_ws_id]
        elif ws_arg == "visible":
            target_ids = sorted(i for i in visible_ws_ids if i > 0)
        elif ws_arg == "all":
            target_ids = sorted({
                int((c.get("workspace") or {}).get("id", -1))
                for c in clients
                if int((c.get("workspace") or {}).get("id", -1)) > 0
            })
        else:
            try:
                target_ids = [int(ws_arg)]
            except ValueError:
                print(f"Invalid workspace: {ws_arg}", file=sys.stderr)
                return 1

    def _ws_of(c: dict[str, Any]) -> int:
        ws = c.get("workspace")
        if isinstance(ws, dict):
            return int(ws.get("id", -1))
        try:
            return int(ws)
        except Exception:
            return -1

    out: dict[str, Any] = {}
    for ws_id in target_ids:
        tiled = [
            c
            for c in clients
            if _ws_of(c) == ws_id
            and not c.get("floating", False)
            and c.get("mapped", True)
            and not c.get("hidden", False)
        ]
        tree = lay.extract_dwindle_tree(tiled)
        expr = format_extracted_tree(tree)
        out[str(ws_id)] = expr

    if args.json:
        print(json.dumps(out))
    else:
        for ws_id in target_ids:
            expr = out[str(ws_id)]
            if expr:
                print(f"TREE       ws:{ws_id}  {expr}")
    return 0


def cmd_arrange(args: argparse.Namespace) -> int:
    lay = _load_layout_module()
    backend = lay.HyprBackend()
    clients = backend.clients()
    active_ws = backend.activeworkspace()
    try:
        active_win = backend.json_cmd("activewindow") or {}
    except Exception:
        active_win = {}

    if args.workspace == "active":
        target_ws = int(active_ws.get("id", 1))
    else:
        try:
            target_ws = int(args.workspace)
        except ValueError:
            print(f"Invalid workspace ID: {args.workspace}", file=sys.stderr)
            return 1

    # Verify workspace uses dwindle layout (arrange relies on dwindle preselect/splitratio).
    opt = backend.get_option("general:layout")
    layout_name = str((opt or {}).get("str") or "dwindle").lower()
    if layout_name != "dwindle" and not args.dry_run:
        print(
            f"oma-use arrange requires Hyprland dwindle layout (current general:layout is {layout_name!r})",
            file=sys.stderr,
        )
        return 1

    try:
        parsed = parse_spec(args.spec)
        tree, by_addr = resolve_tree(parsed, clients, target_ws, append_rest=args.append_rest)
    except SpecError as exc:
        print(f"oma-use arrange: {exc}", file=sys.stderr)
        return 1

    restore_addr: str | None = None
    if args.focus:
        try:
            restore_addr = str(resolve_window(args.focus, clients, target_ws)["address"])
        except SpecError as exc:
            print(f"oma-use arrange: --focus {exc}", file=sys.stderr)
            return 1
    elif not args.no_restore:
        orig = str(active_win.get("address") or "")
        if orig:
            restore_addr = orig

    ops = plan_arrange_ops(tree, by_addr, target_ws, restore_focus=restore_addr)
    tree_str = format_node(tree)

    if args.dry_run:
        payload = {
            "ok": True,
            "dryRun": True,
            "workspace": target_ws,
            "tree": tree_str,
            "opCount": len(ops),
            "ops": [lu for lu, _ in ops],
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"DRY-RUN ws:{target_ws}  {tree_str}  ({len(ops)} atomic ops)")
            for lu, _ in ops:
                print(f"  dispatch {lu}")
        return 0

    ok = backend.batch(ops)
    if not ok:
        _recover_staged(backend, target_ws)
        print("oma-use arrange: hyprctl batch failed (recovered any staged windows)", file=sys.stderr)
        return 1

    # Fetch updated geometry for verification output.
    updated_clients = backend.clients()
    ws_windows = [
        c for c in updated_clients if (c.get("workspace") or {}).get("id") == target_ws
    ]
    ws_windows.sort(key=lambda c: ((c.get("at") or [0, 0])[0], (c.get("at") or [0, 0])[1]))
    final_tree = format_extracted_tree(
        lay.extract_dwindle_tree([c for c in ws_windows if not c.get("floating", False)])
    )

    if args.json:
        print(json.dumps({
            "ok": True,
            "workspace": target_ws,
            "tree": final_tree or tree_str,
            "opCount": len(ops),
            "windows": [
                {
                    "address": c.get("address"),
                    "at": c.get("at"),
                    "size": c.get("size"),
                    "class": c.get("class"),
                    "title": c.get("title"),
                }
                for c in ws_windows
            ],
        }, indent=2))
    else:
        print(f"ARRANGED   ws:{target_ws}  {final_tree or tree_str}")
        for c in ws_windows:
            at = c.get("at") or [0, 0]
            sz = c.get("size") or [0, 0]
            print(f" {c.get('address')}  ws:{target_ws:<2}  {at[0]},{at[1]:<6} {sz[0]}x{sz[1]:<7}  {c.get('class',''):<28} {c.get('title','')[:60]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oma-use-arrange")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_arr = sub.add_parser("arrange", help="Declaratively arrange windows in 1 atomic frame")
    p_arr.add_argument("spec", help='Layout expression, e.g. "0xA/0xB | 0xC | 0xD/0xE | 0xF"')
    p_arr.add_argument("-w", "--workspace", default="active", help="Target workspace ID or 'active'")
    p_arr.add_argument("--append-rest", action="store_true", help="Append unmentioned workspace windows in a trailing column")
    p_arr.add_argument("--focus", default=None, help="Window address/query to focus after arranging")
    p_arr.add_argument("--no-restore", action="store_true", help="Do not restore previous focus")
    p_arr.add_argument("--dry-run", action="store_true", help="Print planned tree and Hyprland ops without executing")
    p_arr.add_argument("-j", "--json", action="store_true", help="JSON output")

    p_tree = sub.add_parser("tree", help="Print dwindle binary split tree for workspace(s)")
    p_tree.add_argument("-w", "--workspace", default="visible", help="Workspace ID, visible, active, or all")
    p_tree.add_argument("--from-stdin", action="store_true", help="Read windows JSON array from stdin instead of calling hyprctl")
    p_tree.add_argument("-j", "--json", action="store_true", help="JSON output")

    args = parser.parse_args(argv)
    if args.cmd == "arrange":
        return cmd_arrange(args)
    if args.cmd == "tree":
        return cmd_tree(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
