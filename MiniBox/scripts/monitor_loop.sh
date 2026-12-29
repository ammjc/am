#!/usr/bin/env bash
# 监控循环：每 10 秒对所有存活容器采样一次（由 systemd 服务启动）
set -u
cd "$(dirname "$0")/.." || exit 1
CG="/sys/fs/cgroup/minibox"

while true; do
    if [ -d "$CG" ]; then
        for d in "$CG"/*/; do
            [ -d "$d" ] || continue
            name=$(basename "$d")
            # 跳过控制文件，只处理容器目录
            case "$name" in cgroup.*|cpu.*|memory.*|pids.*) continue ;; esac
            python3 minibox.py monitor --name "$name" 2>/dev/null || true
        done
    fi
    sleep 10
done
