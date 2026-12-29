#!/usr/bin/env bash
# T5 并发：10 个容器并发启动并检查目录清理
set -u
OK=0
PIDS=""
for i in $(seq 1 10); do
    sudo python3 minibox.py run --network none --rm --name "c$i-$$" --rootfs ./rootfs -- /bin/true >/dev/null 2>&1 &
    PIDS="$PIDS $!"
done
for p in $PIDS; do
    if wait "$p"; then OK=$((OK + 1)); fi
done
# 检查无残留 cgroup
LEFT=$(find /sys/fs/cgroup/minibox -maxdepth 1 -type d -name "c*-$$" 2>/dev/null | wc -l)
if [ "$OK" -eq 10 ] && [ "$LEFT" -eq 0 ]; then
    echo "ok - T5 concurrency 10/10, no residue"
    exit 0
else
    echo "not ok - T5 concurrency ($OK/10, residue=$LEFT)"
    exit 1
fi
