#!/usr/bin/env bash
# ============================================================
# MiniBox 公网部署 · 第 2 步：在 WSL2(Ubuntu) 内一键部署
# 作用：
#   1. 安装依赖(python3 / curl)
#   2. 安装 cloudflared(用于生成公网隧道)
#   3. 以 root 启动真实 MiniBox Web 后端(监听 127.0.0.1:8080)
#   4. 启动 cloudflared 隧道，把 8080 暴露成公网 https 地址
#   5. 生成随机 token，打印完整公网访问地址
#
# 用法(在 WSL2 的 Ubuntu 终端里)：
#   cd /mnt/c/Users/Tim/WorkBuddy/2026-12-02-14-27-48/MiniBox/deploy
#   sudo bash 02_wsl_deploy.sh
#
# 注意：本脚本需在 WSL2 内运行，不能直接在 Windows 的 Git Bash 里跑。
# ============================================================
set -euo pipefail

# ---------- 路径配置 ----------
# Windows 的 C 盘在 WSL 里挂载为 /mnt/c
WIN_PROJECT="/mnt/c/Users/Tim/WorkBuddy/2026-12-02-14-27-48/MiniBox"
# 桌面那份项目作为备选
DESKTOP_PROJECT="/mnt/c/Users/Tim/Desktop/MiniBox"

PORT="${MINIBOX_PORT:-8080}"

echo "============================================================"
echo " MiniBox 公网部署 · 第 2 步（在 WSL2 内运行）"
echo "============================================================"

# ---------- 0. 环境检查 ----------
if [ "$(id -u)" != "0" ]; then
  echo "错误：请用 sudo 运行本脚本（需要 root 权限）。" >&2
  exit 1
fi
if ! grep -qi microsoft /proc/version; then
  echo "警告：当前似乎不是 WSL 环境，namespace/cgroup 可能无法正常工作。"
fi

# 选定项目目录
PROJECT=""
for d in "$WIN_PROJECT" "$DESKTOP_PROJECT"; do
  if [ -f "$d/minibox.py" ] && [ -d "$d/minibox_web" ] && [ -f "$d/web/index.html" ]; then
    PROJECT="$d"
    break
  fi
done
if [ -z "$PROJECT" ]; then
  echo "错误：未找到 MiniBox 项目（需含 minibox.py / minibox_web / web）。" >&2
  exit 1
fi
echo "项目目录：$PROJECT"

# ---------- 1. 安装依赖 ----------
echo "[1/5] 安装系统依赖…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-pip curl ca-certificates >/dev/null

# 检测 cgroup v2
if [ -d /sys/fs/cgroup/cgroup.controllers ] || [ -f /sys/fs/cgroup/cgroup.controllers ]; then
  echo "      cgroup v2 已就绪"
else
  echo "      警告：未检测到 cgroup v2，资源限额功能可能不可用"
fi

# ---------- 2. 安装 cloudflared ----------
echo "[2/5] 安装 cloudflared 隧道工具…"
if ! command -v cloudflared >/dev/null 2>&1; then
  ARCH="$(dpkg --print-architecture)"
  case "$ARCH" in
    amd64) CF_ARCH="cloudflared-linux-amd64" ;;
    arm64) CF_ARCH="cloudflared-linux-arm64" ;;
    *) echo "错误：不支持的架构 $ARCH" >&2; exit 1 ;;
  esac
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/${CF_ARCH}" -o /usr/local/bin/cloudflared \
    || { echo "错误：cloudflared 下载失败（可能是网络问题，可手动下载后放到 /usr/local/bin）。" >&2; exit 1; }
  chmod +x /usr/local/bin/cloudflared
fi
cloudflared --version | head -1

# ---------- 3. 生成 token 并启动后端 ----------
echo "[3/5] 启动 MiniBox Web 后端…"
TOKEN="$(openssl rand -hex 12 2>/dev/null || head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"

# 停掉旧进程
pkill -f "minibox_web.app" 2>/dev/null || true
sleep 1

cd "$PROJECT"
# 用 setsid + nohup 让后端脱离终端常驻
MINIBOX_WEB_AUDIT="$PROJECT/deploy/audit.log" setsid nohup python3 -m minibox_web.app \
  --host 127.0.0.1 --port "$PORT" --token "$TOKEN" > "$PROJECT/deploy/backend.log" 2>&1 < /dev/null &

sleep 3
if ! curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
  echo "错误：后端启动失败，请查看 $PROJECT/deploy/backend.log" >&2
  tail -20 "$PROJECT/deploy/backend.log" >&2
  exit 1
fi
echo "      后端已就绪：http://127.0.0.1:$PORT"

# ---------- 4. 启动公网隧道 ----------
echo "[4/5] 启动 cloudflared 公网隧道（可能需要 10-30 秒）…"
pkill -f "cloudflared tunnel" 2>/dev/null || true
sleep 1
setsid nohup cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" \
  > "$PROJECT/deploy/tunnel.log" 2>&1 < /dev/null &

# 轮询等待公网地址出现
TUNNEL_URL=""
for i in $(seq 1 40); do
  TUNNEL_URL="$(grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$PROJECT/deploy/tunnel.log" | head -1 || true)"
  if [ -n "$TUNNEL_URL" ]; then break; fi
  sleep 1
done
if [ -z "$TUNNEL_URL" ]; then
  echo "错误：隧道未生成公网地址，请查看 $PROJECT/deploy/tunnel.log" >&2
  tail -30 "$PROJECT/deploy/tunnel.log" >&2
  exit 1
fi
echo "      隧道已建立：$TUNNEL_URL"

# ---------- 5. 保存访问信息 ----------
echo "[5/5] 保存访问信息…"
cat > "$PROJECT/deploy/PUBLIC_URL.txt" <<EOF
MiniBox 公网访问地址（分享给任何人即可使用）
================================================
完整地址：${TUNNEL_URL}/?token=${TOKEN}

访问令牌：${TOKEN}
本地端口：${PORT}

说明：
- 该地址为 cloudflared 免费临时隧道，脚本停止或电脑重启后会失效，需重新运行本脚本生成新地址。
- 后端以 root 运行，请勿用于生产或存放敏感数据。
- 若要长期稳定地址，请改用 Cloudflare 账号 + 固定隧道，或部署到 Linux 云服务器。
EOF

echo ""
echo "============================================================"
echo " 部署完成！"
echo "============================================================"
echo " 公网地址：${TUNNEL_URL}/?token=${TOKEN}"
echo " 已保存到：$PROJECT/deploy/PUBLIC_URL.txt"
echo ""
echo " 复制上面完整地址到浏览器，即可看到真实终端并敲命令。"
echo " 注意：此地址是临时的，电脑重启或隧道停止后会变化。"
echo "============================================================"
