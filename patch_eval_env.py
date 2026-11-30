#!/usr/bin/env python3
"""把 HARBOR_NO_EGRESS_CONTROL / KIT_PLATFORM 加进 eval/run.py 的环境白名单。

背景（2026-11-30 实测）：
`eval/run.py` 用一份**最小环境白名单** `HARBOR_ENV` 启动 `harbor run`，
目的是不把用户的 API key 带进子进程。白名单里没有我们新加的两个变量，
所以即使 shell 里 export 了，Harbor 也看不到：

- `HARBOR_NO_EGRESS_CONTROL` 被过滤 → harbor 仍启用 egress sidecar →
  nft 在容器 netns 里报 `Errno 93`（见 tools/patch_harbor_no_egress.py）
- `KIT_PLATFORM` 被过滤 → kit 仍按 linux/amd64 找镜像

补丁只是把这两个名字加进白名单，不改变其他行为。

用法：python3 patch_eval_env.py [--revert]
"""
from __future__ import annotations

import pathlib
import sys

ANCHOR = '''    "DOCKER_DEFAULT_PLATFORM",
    "DOCKER_API_VERSION",'''

ADDED = '''    "DOCKER_DEFAULT_PLATFORM",
    "DOCKER_API_VERSION",
    # local-run overrides; see tools/patch_harbor_no_egress.py and
    # tools/patch_kit_platform.py
    "HARBOR_NO_EGRESS_CONTROL",
    "KIT_PLATFORM",'''


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent.parent
    p = root / "ple-main" / "eval" / "run.py"
    if not p.exists():
        p = pathlib.Path.home() / "ple" / "ple-main" / "eval" / "run.py"
    if not p.exists():
        raise SystemExit(f"not found: {p}")

    src = p.read_text()
    bak = p.with_suffix(".py.bak-env")

    if "--revert" in sys.argv:
        if not bak.exists():
            print("no backup:", bak)
            return 1
        p.write_text(bak.read_text())
        print("reverted:", p)
        return 0

    if "HARBOR_NO_EGRESS_CONTROL" in src:
        print("already patched:", p)
        return 0
    if ANCHOR not in src:
        print("FAIL: anchor not found", file=sys.stderr)
        return 1

    bak.write_text(src)
    p.write_text(src.replace(ANCHOR, ADDED, 1))
    print("patched:", p)
    print("  HARBOR_NO_EGRESS_CONTROL and KIT_PLATFORM now reach Harbor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
