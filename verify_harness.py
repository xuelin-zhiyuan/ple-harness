#!/usr/bin/env python3
"""检查一个 harness 目录的 serve.py 是否完整可用。

背景（2026-11-30 实测）：harness13 第一次构建时，patch_finish_gate.py 引用了
`self.thin_deliverables()`，但那个方法是 patch_content_gate.py 加的 —— 而
构建时用错了基础 harness（harness8，没有内容门），于是运行时报
`AttributeError: 'Agent' object has no attribute 'thin_deliverables'`，
整个任务 18 秒就挂了。

这个脚本在跑评测之前把这类问题拦住。

用法：python3 verify_harness.py <harness 目录> [更多目录...]
"""
from __future__ import annotations

import ast
import pathlib
import sys

# 每个补丁会引入的标记
REQUIRED_MARKERS = {
    "patch_think": ["THINK_DISABLED"],
    "patch_content_gate": ["thin_deliverables", "_CONTENT_GATE_SCRIPT"],
    "patch_finish_gate": ["finish_gate"],
    "patch_gate_timing": ["PLE_GATE_STEPS"],
}


def verify(d: pathlib.Path) -> list[str]:
    problems: list[str] = []
    serve = d / "serve.py"
    if not serve.exists():
        return [f"{d}: no serve.py"]
    src = serve.read_text()

    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"{d}: serve.py does not parse: {e}"]

    # every attribute this file calls on self must exist as a method here or
    # on one of the classes this file defines (self.call_tool and friends come
    # from MCPServer, which is defined in the same file)
    methods = {
        n.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for n in node.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    # attributes that the OpenAI SDK / stdlib supply, or that are set as
    # instance attributes in __init__ (not methods)
    known_dynamic = {"call_tool", "initialize", "list_tools", "tools", "client"}
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "self"
    }
    missing = sorted(called - methods - known_dynamic)
    if missing:
        problems.append(
            f"{d}: serve.py calls self.{', self.'.join(missing)} "
            "but defines no such method"
        )

    # the embedded gate script must parse as python
    marker = "_CONTENT_GATE_SCRIPT = \"\"\""
    i = src.find(marker)
    if i >= 0:
        j = src.find('"""', i + len(marker))
        body = src[i + len(marker):j]
        inner = [
            l for l in body.splitlines()
            if not l.startswith("python3 - <<'PY'") and l.strip() != "PY"
        ]
        try:
            ast.parse("\n".join(inner))
        except SyntaxError as e:
            problems.append(f"{d}: embedded gate script does not parse: {e}")

    # report which patches are in, so a build order mistake is visible
    present = [
        name
        for name, marks in REQUIRED_MARKERS.items()
        if all(m in src for m in marks)
    ]
    print(f"{d}: patches present: {', '.join(present) or 'none'}")
    return problems


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    problems: list[str] = []
    for arg in sys.argv[1:]:
        problems.extend(verify(pathlib.Path(arg)))
    for p in problems:
        print("PROBLEM:", p)
    if problems:
        print(f"\n{len(problems)} problem(s) found")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
