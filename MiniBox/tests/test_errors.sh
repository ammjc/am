#!/usr/bin/env bash
# T4 异常：指定不存在的 rootfs，应打印错误并退出，不留 cgroup
set -u
NAME="t4-$$"
ERR=$(sudo python3 minibox.py run --name "$NAME" --rootfs /nonexistent/rootfs -- /bin/sh 2>&1)
RC=$?
CG="/sys/fs/cgroup/minibox/$NAME"
if echo "$ERR" | grep -qi 'rootfs not found' && [ ! -e "$CG" ]; then
    echo "ok - T4 bad rootfs rejected (rc=$RC)"
    exit 0
else
    echo "not ok - T4 bad rootfs handling (rc=$RC, err='$ERR')"
    exit 1
fi
