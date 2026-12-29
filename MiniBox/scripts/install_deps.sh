#!/usr/bin/env bash
# 安装 MiniBox 构建与测试所需的依赖（仅 Ubuntu/Debian）
set -euo pipefail

echo "[*] apt update"
sudo apt-get update

echo "[*] install packages"
sudo apt-get install -y \
    python3 \
    python3-pip \
    make \
    git \
    util-linux \
    strace \
    stress-ng \
    iproute2 \
    busybox-static \
    libcap2 \
    systemd

echo "[*] 检查 cgroup v2 挂载"
if mount | grep -q 'cgroup2 on /sys/fs/cgroup'; then
    echo "[+] cgroup v2 已挂载"
else
    echo "[!] 未检测到 cgroup v2，请在 GRUB 添加 systemd.unified_cgroup_hierarchy=1 后重启"
fi

echo "[*] 完成"
