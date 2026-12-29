#!/usr/bin/env bash
# 用 busybox-static 生成一个最小 rootfs，供容器切换根文件系统
set -euo pipefail

ROOTFS="${1:-./rootfs}"
echo "[*] 生成 rootfs: $ROOTFS"

mkdir -p "$ROOTFS"/{bin,sbin,etc,proc,dev,tmp,lib,lib64,usr/bin,usr/sbin}

# 复制 busybox 静态二进制并建立 applet 符号链接
BB=$(command -v busybox || echo /bin/busybox)
if [ ! -x "$BB" ]; then
    echo "[!] busybox 未安装，请先运行 scripts/install_deps.sh" >&2
    exit 1
fi
cp "$BB" "$ROOTFS/bin/busybox"
for app in sh ls cat echo hostname ps mount mkdir rm sleep kill ping true false wc id pwd touch grep head; do
    ln -sf /bin/busybox "$ROOTFS/bin/$app"
done
ln -sf /bin/busybox "$ROOTFS/sbin/init"

# 基础配置
echo "root:x:0:0:root:/root:/bin/sh" > "$ROOTFS/etc/passwd"
echo "root:x:0:" > "$ROOTFS/etc/group"
echo "127.0.0.1 localhost" > "$ROOTFS/etc/hosts"
echo "minibox" > "$ROOTFS/etc/hostname"

# 设备节点在容器内 tmpfs 上按需创建。

echo "[+] rootfs 生成完成: $ROOTFS"
find "$ROOTFS" -maxdepth 2 | sed -n '1,20p'
