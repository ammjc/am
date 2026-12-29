#!/usr/bin/env bash
# T1 正常：验证 hostname 与进程视图隔离
set -u
NAME="t1-$$"
OUT=$(sudo python3 minibox.py run --network none --rm --name "$NAME" --rootfs ./rootfs -- /bin/sh -c 'echo HOST=$(hostname); echo NPROC=$(ps | wc -l)' 2>&1)
HOST=$(echo "$OUT" | grep -o 'HOST=[^ ]*' | cut -d= -f2)
NPROC=$(echo "$OUT" | sed -n 's/^NPROC= *//p')
if [ "$HOST" = "$NAME" ] && [ "${NPROC:-0}" -gt 0 ] && [ "${NPROC:-100}" -lt 12 ]; then
    echo "ok - T1 hostname isolated ($HOST)"
    exit 0
else
    echo "not ok - T1 hostname mismatch (got '$HOST')"
    exit 1
fi
