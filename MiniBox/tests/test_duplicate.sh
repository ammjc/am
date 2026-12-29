#!/usr/bin/env bash
# T6 边界：重复创建同名容器，应返回冲突错误且不覆盖
set -u
NAME="dup-$$"
sudo python3 minibox.py run --network none --rm --name "$NAME" --rootfs ./rootfs -- /bin/sh -c 'sleep 3' >/dev/null 2>&1 &
P=$!
sleep 0.5
ERR=$(sudo python3 minibox.py run --network none --rm --name "$NAME" --rootfs ./rootfs -- /bin/true 2>&1)
if echo "$ERR" | grep -qi 'already exists'; then
    echo "ok - T6 duplicate name rejected"
else
    echo "not ok - T6 duplicate name handling (err='$ERR')"
fi
wait "$P" 2>/dev/null
