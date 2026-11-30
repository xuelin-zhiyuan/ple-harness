#!/usr/bin/env bash
# 在 GB10 上跑 PLE 评测。把「这台机器的特殊之处」集中在一处。
#
# 为什么需要这个脚本（2026-11-30/12-01 实测）：
# GB10 是 aarch64 + NVIDIA 内核（7.0.0-1025-nvidia），而 PLE 的评测环境
# 钉死 linux/amd64，且 agent 阶段要求 no-network —— Harbor 用 nftables
# sidecar 实现隔离，而那台机器的容器 netns 建不了 NETLINK_NETFILTER socket。
#
# 三个补丁一起才让它跑起来（都在 ~/ple/tools/）：
#   1. patch_harbor_no_egress.py       跳过 nft sidecar
#   2. patch_harbor_allow_no_network.py 放行 no-network 任务（不隔离）
#   3. patch_kit_platform.py           PLATFORM 可被环境变量覆盖
#   4. patch_eval_env.py               让上面两个变量穿透 eval/run.py 的白名单
#
# 代价：**本地跑分没有网络隔离**，分数只用于看趋势。正式提交必须在
# 官方环境跑（那里隔离是完整的）。
#
# 用法：
#   ./run-gb10.sh <harness 目录> [额外参数...]
#   ./run-gb10.sh ~/ple/harness13 --tasks wind-diaphragm-shear --trials 1
set -euo pipefail

HARNESS="${1:?用法: $0 <harness 目录> [额外参数...]}"
shift || true

export HARBOR_NO_EGRESS_CONTROL=1   # 跳过 nft sidecar
export KIT_PLATFORM=linux/arm64     # 原生 arm64，不用 QEMU
export PATH="/home/xuelin/.local/bin:${PATH}"

PLE_ROOT="${PLE_ROOT:-/home/xuelin/ple}"
TASKS_DIR="${TASKS_DIR:-$HOME/.cache/plebench/tasks/9ca4de831267dd81750f958c6c6c58df6407104b/tasks}"
MODEL_URL="${MODEL_URL:-http://127.0.0.1:11434/v1}"
PYTHON="${PYTHON:-$HOME/ple-venv/bin/python}"

echo "== GB10 local run =="
echo "  harness : $HARNESS"
echo "  tasks   : $TASKS_DIR"
echo "  model   : $MODEL_URL"
echo "  platform: $KIT_PLATFORM (native)"
echo "  NOTE    : no network isolation in this mode - local scores only"
echo

cd "$PLE_ROOT/ple-main"
exec "$PYTHON" eval/run.py "$HARNESS" \
  --env-file "$HARNESS/local.env" \
  --model-base-url "$MODEL_URL" \
  --tasks-dir "$TASKS_DIR" \
  "$@"
