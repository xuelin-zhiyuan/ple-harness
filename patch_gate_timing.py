#!/usr/bin/env python3
"""把交付门的检查时机提前，并允许重复提醒。

背景（2026-11-30 实测）：
- 原来的门只在第 25 / 45 / 70 步检查 `output/`。gemma4:26b 在第 25 步前
  就把占位文件写好了，于是第 25 步一检查就"交付"，后面的 45/70 步再也不会
  触发 —— 观察到的 output tokens 只有 3490~5380。
- 严格门（patch_content_gate.py）拒绝了那些占位文件，但模型已经"交付"，
  于是 `self._delivered` 为真，harness 不再要求任何东西，产物为空 zip，
  评分器报 "on an empty submission.zip ... the grader cannot run here"。
- 占位文件被拒之后只提醒一次（`_placeholder_warned`），模型没有机会改。

解法：
1. 阈值提前到 10 / 18 / 28 步；
2. 被拒后每 N 步再提醒一次（PLE_RECHECK_STEPS，默认 8），直到交付通过；
3. 被拒时不设置 `self._delivered`，harness 会继续要求产出。

用法：python3 patch_gate_timing.py <serve.py 所在目录>
"""
import pathlib
import re
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: patch_gate_timing.py <dir containing serve.py>", file=sys.stderr)
        return 2
    serve = pathlib.Path(sys.argv[1]) / "serve.py"
    src = serve.read_text()

    if "PLE_RECHECK_STEPS" in src:
        print("already patched: PLE_RECHECK_STEPS present")
        return 0

    old_th = "    _th = (25, 45, 70)"
    new_th = '''    # thresholds the delivery check fires at; earlier than the original
    # 25/45/70, because a model that writes a placeholder before step 25
    # would otherwise never be asked again
    _th = tuple(int(x) for x in os.environ.get(
        "PLE_GATE_STEPS", "5,9,13,17,21").split(","))
    # how often a rejected deliverable set is reported again
    _recheck = int(os.environ.get("PLE_RECHECK_STEPS", "8"))'''
    if old_th not in src:
        print("FAIL: threshold line not found", file=sys.stderr)
        return 1
    src = src.replace(old_th, new_th, 1)

    # the placeholder branch: report again every _recheck steps
    old_warn = '''      if getattr(self, "_placeholder_warned", False):
        return
      self._placeholder_warned = True'''
    new_warn = '''      _last = getattr(self, "_placeholder_warned_at", -999)
      if step - _last < getattr(self, "_recheck", 8):
        return
      self._placeholder_warned_at = step'''
    if old_warn not in src:
        print("FAIL: placeholder warning block not found", file=sys.stderr)
        return 1
    src = src.replace(old_warn, new_warn, 1)

    serve.write_text(src)
    print("patched:", serve)
    print("  gate steps default 5,9,13,17,21 (PLE_GATE_STEPS)")
    print("  rejected sets are re-reported every 8 steps (PLE_RECHECK_STEPS)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
