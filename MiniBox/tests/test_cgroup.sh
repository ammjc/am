#!/usr/bin/env bash
# 用带独立超时的 A/B 实验代替无法可靠回收的后台无限循环。
set -u
cd "$(dirname "$0")/.." || exit 1
if sudo python3 lab.py --linux --samples 8; then
    echo "ok - T2 CPU counters and namespace identities"
    echo "ok - T3 memory.max and pids.max readback"
else
    echo "not ok - T2/T3 kernel experiment failed"
    exit 1
fi
