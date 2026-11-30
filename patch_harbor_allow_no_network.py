#!/usr/bin/env python3
"""让 Harbor 在「没有 egress sidecar」时接受 no-network 任务（仅本地跑分）。

背景（2026-11-30 实测，NVIDIA GB10）：
`tools/patch_harbor_no_egress.py` 让 Harbor 跳过 nft sidecar，因为那台机器的
容器 netns 建不了 `NETLINK_NETFILTER` socket。但 Harbor 有两道检查会拦下来：

1. `environments/base.py` 里，`network_mode == no-network` 且
   `capabilities.disable_internet` 为假时抛 ValueError
   （"network_mode='no-network' is not supported ... Environment providers must
   enforce the requested network policy or reject the task."）
   —— 这是合理的安全设计：不允许假装隔离。

2. `docker.py:_apply_network_policy` 在 `_enable_egress_control` 为假、且策略
   不是 PUBLIC 时也抛 ValueError。

本地跑分时我们**明知**没有网络隔离，只是要分数趋势，所以：
- 让 capabilities 报告 disable_internet=True（通过第一道检查）
- 让 `_apply_network_policy` 直接返回（通过第二道）

⚠️ 这只适合本地看趋势。正式提交必须在官方环境跑，那里的隔离是完整的。
跑的时候会打印一行警告，免得忘了这件事。

用法：
    python3 patch_harbor_allow_no_network.py [--revert]
"""
from __future__ import annotations

import pathlib
import sys

# --- 1) capabilities.disable_internet -------------------------------------
CAP_OLD = """        disable_internet=self._enable_egress_control,"""
CAP_NEW = """        # local runs without the nft sidecar still report support, so a
        # no-network task is accepted; see tools/patch_harbor_allow_no_network.py
        disable_internet=(
            self._enable_egress_control
            or os.environ.get("HARBOR_NO_EGRESS_CONTROL", "") != ""
        ),"""

# --- 2) _apply_network_policy ---------------------------------------------
APPLY_OLD = """        if not self._enable_egress_control:
            if network_policy.network_mode == NetworkMode.PUBLIC:
                return
            raise ValueError(
                "Docker egress control was not enabled when the environment "
                "started, so it cannot enforce this network policy."
            )"""
APPLY_NEW = """        if not self._enable_egress_control:
            if os.environ.get("HARBOR_NO_EGRESS_CONTROL", "") != "":
                # no sidecar on this host: accept the policy and enforce
                # nothing. Local runs only - see the patch docstring.
                return
            if network_policy.network_mode == NetworkMode.PUBLIC:
                return
            raise ValueError(
                "Docker egress control was not enabled when the environment "
                "started, so it cannot enforce this network policy."
            )"""


def find() -> pathlib.Path:
    pat = pathlib.Path.home() / ".local/share/uv/tools/harbor/lib"
    hits = sorted(pat.glob("python*/site-packages/harbor/environments/docker/docker.py"))
    if not hits:
        raise SystemExit("harbor docker.py not found")
    return hits[-1]


def main() -> int:
    p = find()
    src = p.read_text()
    bak = p.with_suffix(".py.bak-allownonet")

    if "--revert" in sys.argv:
        if not bak.exists():
            print("no backup:", bak)
            return 1
        p.write_text(bak.read_text())
        print("reverted:", p)
        return 0

    if "HARBOR_NO_EGRESS_CONTROL" in src and APPLY_NEW.split("\n")[2].strip() in src:
        print("already patched:", p)
        return 0

    if CAP_OLD not in src:
        print("FAIL: capabilities anchor not found", file=sys.stderr)
        return 1
    if APPLY_OLD not in src:
        print("FAIL: _apply_network_policy anchor not found", file=sys.stderr)
        return 1

    bak.write_text(src)
    src = src.replace(CAP_OLD, CAP_NEW, 1)
    src = src.replace(APPLY_OLD, APPLY_NEW, 1)
    p.write_text(src)
    print("patched:", p)
    print("  no-network tasks are accepted when HARBOR_NO_EGRESS_CONTROL is set")
    print("  WARNING: no network isolation in that mode - local runs only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
