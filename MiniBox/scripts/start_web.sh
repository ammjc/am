#!/usr/bin/env bash
# ============================================================
# MiniBox Web 控制台（最终版）一键启动脚本
# 用法：sudo bash scripts/start_web.sh [额外参数]
# 例如：sudo bash scripts/start_web.sh --port 9000
# 说明：Web 控制台已整合进 MiniBox 项目，minibox.py 就在项目根。
# ============================================================
set -euo pipefail

# 定位项目根目录（脚本所在目录的上一级 = MiniBox 项目根）
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "[*] MiniBox Web 控制台启动检查"

# 1) 检查 Python3
if ! command -v python3 >/dev/null 2>&1; then
  echo "[!] 未找到 python3，请先安装：sudo apt install -y python3" >&2
  exit 1
fi

# 2) 检查 root 权限（namespace/cgroup 需要）
if [ "$(id -u)" -ne 0 ]; then
  echo "[!] 需要 root 权限才能运行 MiniBox 容器。正在尝试 sudo 重启..." >&2
  exec sudo bash "$0" "$@"
fi

# 3) 检查关键文件（整合版：minibox.py 就在项目根）
if [ ! -f "$ROOT/minibox.py" ]; then
  echo "[!] 未在 $ROOT 找到 minibox.py，项目结构可能不完整。" >&2
  exit 1
fi
if [ ! -d "$ROOT/web" ] || [ ! -d "$ROOT/minibox_web" ]; then
  echo "[!] 缺少 web/ 或 minibox_web/ 目录。" >&2
  exit 1
fi

# 4) 首次使用提示
if [ ! -d ./rootfs ]; then
  echo "[i] 未检测到 ./rootfs。若首次运行容器，请先执行：sudo bash scripts/make_rootfs.sh"
fi

echo "[+] 检查通过，启动服务（默认仅监听 127.0.0.1）"
echo "[i] 参赛版只允许本机访问，勿分享令牌。"
echo "------------------------------------------------------------"

# 审计日志放到项目目录
export MINIBOX_WEB_AUDIT="$ROOT/audit.log"

exec python3 -m minibox_web.app \
  --minibox-dir "$ROOT" \
  "$@"
