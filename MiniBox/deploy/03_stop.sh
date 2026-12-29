#!/usr/bin/env bash
# ============================================================
# MiniBox 公网部署 · 停止服务脚本
# 用法(在 WSL2 内)：sudo bash 03_stop.sh
# ============================================================
set -euo pipefail
echo "正在停止 MiniBox 后端与 cloudflared 隧道…"
pkill -f "minibox_web.app" 2>/dev/null || true
pkill -f "cloudflared tunnel" 2>/dev/null || true
sleep 1
echo "已停止。"
