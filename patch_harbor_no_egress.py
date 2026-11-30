#!/usr/bin/env python3
"""让 Harbor 跳过 egress sidecar，用于「内核不支持 nftables」的机器。

背景（2026-11-30 实测，NVIDIA GB10 / kernel 7.0.0-1025-nvidia）：
- PLE 的 agent 阶段是 `network_mode = "no-network"`，Harbor 会为此起一个
  egress sidecar，用 `nft` 写 nftables 规则来阻断流量。
- 在那台机器的**容器 network namespace 里**，创建 `NETLINK_NETFILTER`
  socket 直接返回 `Errno 93, Protocol not supported`，sidecar 起不来：
      src/mnl.c:65: Unable to initialize Netlink socket: Protocol not supported
- 已排除的原因（都试过，无效）：
    --privileged / --userns=host / --cap-add ALL / --network host /
    --security-opt apparmor=unconfined / --security-opt seccomp=unconfined
- 关键对照：宿主上 `nsenter -t <容器pid> -n python3 ...` 建同样的 socket
  **成功**。所以 netns 本身没问题，是容器进程自身的能力边界，没有 flag 能绕。
- 与架构无关：arm64 原生 sidecar 和 amd64 模拟 sidecar 报同样的错。

影响：设了 HARBOR_NO_EGRESS_CONTROL=1 之后，agent 容器有网络，不再被
allowlist 限制。**这只适合本地跑分看趋势**，正式提交必须在官方环境跑，
那里的隔离是完整的。

用法：
    python3 patch_harbor_no_egress.py            # 打补丁
    python3 patch_harbor_no_egress.py --revert   # 还原
然后在跑评测前 export HARBOR_NO_EGRESS_CONTROL=1
"""
from __future__ import annotations

import pathlib
import re
import shutil
import sys

GUARD = 'os.environ.get("HARBOR_NO_EGRESS_CONTROL", "") == "" and '

OLD = """        self._enable_egress_control = (
            not self._is_windows_container"""

NEW = """        self._enable_egress_control = (
            # HARBOR_NO_EGRESS_CONTROL=1 skips the nft-based sidecar; see
            # tools/patch_harbor_no_egress.py for why some kernels need it
            os.environ.get("HARBOR_NO_EGRESS_CONTROL", "") == ""
            and not self._is_windows_container"""


def find_docker_py() -> pathlib.Path:
    pat = pathlib.Path.home() / ".local/share/uv/tools/harbor/lib"
    hits = sorted(pat.glob("python*/site-packages/harbor/environments/docker/docker.py"))
    if not hits:
        raise SystemExit("harbor docker.py not found under ~/.local/share/uv/tools/harbor")
    return hits[-1]


def main() -> int:
    revert = "--revert" in sys.argv
    p = find_docker_py()
    bak = p.with_suffix(".py.bak-noegress")
    src = p.read_text()

    if revert:
        if not bak.exists():
            print("no backup to revert from:", bak)
            return 1
        shutil.copy2(bak, p)
        print("reverted:", p)
        return 0

    if "HARBOR_NO_EGRESS_CONTROL" in src:
        print("already patched:", p)
        return 0

    if OLD not in src:
        print("FAIL: anchor not found in", p, file=sys.stderr)
        return 1

    shutil.copy2(p, bak)
    p.write_text(src.replace(OLD, NEW, 1))
    print("patched:", p)
    print("  backup:", bak)
    print("  turn it on with: export HARBOR_NO_EGRESS_CONTROL=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
