#!/usr/bin/env python3
"""让 kit 的 PLATFORM 可被 KIT_PLATFORM 覆盖，默认仍是 linux/amd64。

背景（2026-11-30 实测）：
- `kit/stack.py` 里 `PLATFORM = "linux/amd64"` 是硬编码的，注释写着
  "the evaluation server's; Docker on Apple Silicon emulates it"。
- 在 NVIDIA GB10（aarch64）上，用 QEMU 模拟 amd64 跑评测有两个问题：
    1. `uv` 二进制在 QEMU 下直接 SIGSEGV，serve 镜像装不上依赖；
    2. 整个评测慢到不可用（原生 602 秒的任务，模拟下要数倍时间）。
- 但官方要求本地与评测服务器一致，所以**默认值不能动**。

做法：读环境变量，默认还是 amd64。本地想原生跑就 export KIT_PLATFORM=linux/arm64。

注意：用 arm64 跑出来的分数只用于本地看趋势，不能当作与官方一致的成绩。
"""
from __future__ import annotations

import pathlib
import sys

OLD = '''# the evaluation server's; Docker on Apple Silicon emulates it
PLATFORM = "linux/amd64"'''

NEW = '''# the evaluation server's; Docker on Apple Silicon emulates it.
# KIT_PLATFORM overrides it for local runs on a host that cannot usefully
# emulate amd64 (see tools/patch_harbor_no_egress.py). Leave it unset to get
# exactly the images the evaluation server uses.
PLATFORM = os.environ.get("KIT_PLATFORM", "linux/amd64")'''


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent.parent
    if not (root / "kit").is_dir():
        root = pathlib.Path.home() / "ple" / "ple-main"
    p = root / "kit" / "stack.py"
    if not p.exists():
        raise SystemExit(f"not found: {p}")

    src = p.read_text()
    if "KIT_PLATFORM" in src:
        print("already patched:", p)
        return 0
    if OLD not in src:
        print("FAIL: anchor not found", file=sys.stderr)
        return 1
    p.with_suffix(".py.bak-platform").write_text(src)
    p.write_text(src.replace(OLD, NEW, 1))
    print("patched:", p)
    print("  default stays linux/amd64; export KIT_PLATFORM=linux/arm64 to override")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
