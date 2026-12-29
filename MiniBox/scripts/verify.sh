#!/usr/bin/env bash
# 在专用 Ubuntu 测试机执行。不会安装软件、连接公网或修改防火墙。
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$(id -u)" != 0 ]; then
  echo "请使用 sudo bash scripts/verify.sh" >&2
  exit 2
fi
python3 lab.py --doctor
python3 -m unittest discover -s tests/unit
python3 lab.py --linux
echo "内核实验已完成。打开 web/lab.html，导入 evidence/linux.json。"
