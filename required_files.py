#!/usr/bin/env python3
"""从任务的 task.md / instruction.md 里提取「必须交付的文件名」。

用途：PLE 的评分器按文件逐个检查（CT_SCHEDULE_P.dxf、G12_DXF 之类），
少一个文件就整族归零。但 harness 的交付门只看「有没有文件」，所以模型
交一个只含 design_basis.md 的 zip 也会被当成完成。

实测（2026-11-30）：heat-rejection-life-cycle-cost 那次模型只交了
design_basis.md + constraint_register.csv，评分器直接报
"on an empty submission.zip it exits 0 ... the grader cannot run here"。

提取方式：扫 `task.md` 里形如 `NAME.ext` 的反引号代码片段。
- `CT_CALC_P.xlsx` / `CT_SCHEDULE_P.dxf` 里的 `P` 是占位符（本题是
  CUP/ANNEX/LAB 三台机组），展开成通配 `CT_CALC_*.xlsx`。
- `task.md` 本身、以及带路径的 `templates/xxx` 不是交付物，排除。

用法：python3 required_files.py <task_md 路径> [更多路径...]
输出：每行一个通配模式。
"""
from __future__ import annotations

import pathlib
import re
import sys

CODE = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]{1,6})`")
# placeholders the task statement uses for "one per unit"
PLACEHOLDER = re.compile(r"^(?P<stem>.*?)_P(?P<ext>\.[A-Za-z0-9]{1,6})$")

# files that belong to the task input, not to the deliverable
INPUT_ONLY = {
    "task.md",
    "instruction.md",
    # submission.zip is the container of the deliverable, not a file in it
    "submission.zip",
}


def patterns_from(text: str) -> list[str]:
    out: list[str] = []
    for raw in CODE.findall(text):
        name = raw.strip()
        if name in INPUT_ONLY:
            continue
        if "/" in name:
            # `templates/foo.xlsx` and friends are inputs
            continue
        low = name.lower()
        if low.endswith((".md", ".txt")) and name in INPUT_ONLY:
            continue
        m = PLACEHOLDER.match(name)
        if m:
            out.append(f"{m.group('stem')}*{m.group('ext')}")
        else:
            out.append(name)
    # keep order, drop duplicates
    seen: set[str] = set()
    uniq: list[str] = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    pats: list[str] = []
    for arg in sys.argv[1:]:
        p = pathlib.Path(arg)
        if not p.exists():
            continue
        pats.extend(patterns_from(p.read_text(encoding="utf-8", errors="replace")))
    seen: set[str] = set()
    for p in pats:
        if p in seen:
            continue
        seen.add(p)
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
