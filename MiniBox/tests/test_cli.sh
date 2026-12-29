#!/usr/bin/env bash
# T7 命令层：不依赖 root，验证扩展命令与参数校验
set -u
cd "$(dirname "$0")/.." || exit 1

if python3 minibox.py version 2>/dev/null | grep -q 'MiniBox version'; then
    echo "ok - T7 version command"
else
    echo "not ok - T7 version command"
fi

if python3 minibox.py network ls 2>/dev/null | grep -q 'bridge'; then
    echo "ok - T7 network ls"
else
    echo "not ok - T7 network ls"
fi

ERR=$(python3 minibox.py run --name bad_name --rootfs ./rootfs -- /bin/sh 2>&1)
if echo "$ERR" | grep -q '容器名只能包含字母、数字与连字符'; then
    echo "ok - T7 invalid name rejected"
else
    echo "not ok - T7 invalid name rejected"
fi

ERR=$(python3 minibox.py run --name t7 --rootfs ./rootfs -m 12x -- /bin/sh 2>&1)
if echo "$ERR" | grep -q 'invalid size'; then
    echo "ok - T7 invalid memory unit rejected"
else
    echo "not ok - T7 invalid memory unit rejected"
fi
