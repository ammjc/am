"""MiniBox Web 控制台主服务。

用 Python 标准库 http.server 实现，零第三方依赖：
- 静态文件：托管 web/ 目录下的前端页面
- REST API：/api/containers、/api/images、/api/events、/api/info、/api/health
- WebSocket：/ws?token=xxx 提供交互式终端

安全特性见 security.py；终端底层见 shell.py。
参赛构建只允许回环地址。
"""
import os
import sys
import json
import base64
import hashlib
import struct
import socket
import threading
import argparse
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from . import security
from . import shell as shell_mod
from . import state_reader

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class ServerState:
    """全局共享状态：保存配置、token 与活跃会话。"""
    def __init__(self, args):
        self.args = args
        self.token = args.token or security.new_token()
        self.sessions = set()
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    """HTTP 请求处理器，每个连接一个线程。"""

    server_version = "MiniBoxWeb/1.0"

    @property
    def state(self):
        return self.server.app_state

    # ---------- 基础响应工具 ----------
    def _send(self, code: int, body: bytes | str, content_type: str = "text/plain; charset=utf-8", extra: dict | None = None) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data: dict, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        """精简访问日志：只打印一行，避免刷屏。"""
        sys.stderr.write(f"[web] {self.address_string()} {getattr(self, 'command', '-')}\n")

    # ---------- GET 路由 ----------
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/ws":
            self._handle_websocket(query)
            return

        if path.startswith("/api/"):
            if path != "/api/health" and not security.check_token(
                self.headers.get("X-Token", ""), self.state.token
            ):
                self._json({"error": "unauthorized"}, 401)
                return
            self._handle_api(path)
            return

        # 静态文件：根路径返回 index.html
        self._serve_static(path)

    def _handle_api(self, path: str) -> None:
        """REST API：只读查询，不执行命令。"""
        if path == "/api/health":
            self._json({"ok": True, "service": "minibox-web"})
        elif path == "/api/info":
            info = state_reader.host_info()
            info["version"] = "1.1.0"
            self._json(info)
        elif path == "/api/containers":
            self._json({"containers": state_reader.list_containers()})
        elif path == "/api/images":
            self._json({"images": state_reader.list_images()})
        elif path == "/api/events":
            self._json({"events": state_reader.list_events()})
        else:
            self._json({"error": "not found"}, 404)

    def _serve_static(self, path: str) -> None:
        """从 web/ 目录提供静态文件，防止路径穿越。"""
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        base = os.path.realpath(self.state.args.web_dir)
        target = os.path.realpath(os.path.join(base, rel))

        # 路径穿越防护：目标必须在 web_dir 之内
        if not target.startswith(base + os.sep) and target != base:
            self._send(403, "Forbidden")
            return
        if not os.path.isfile(target):
            self._send(404, "Not Found")
            return

        ext = os.path.splitext(target)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
        }.get(ext, "application/octet-stream")
        with open(target, "rb") as f:
            self._send(200, f.read(), ctype)

    # ---------- WebSocket ----------
    def _handle_websocket(self, query: dict) -> None:
        """处理 WebSocket 升级握手与后续帧。"""
        # token 认证：连接必须携带正确 token
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + self.headers.get("Host", ""):
            self._send(403, "Forbidden")
            return
        provided = query.get("token", [""])[0]
        if not security.check_token(provided, self.state.token):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self._send(400, "Missing Sec-WebSocket-Key")
            return

        accept = base64.b64encode(
            hashlib.sha1((key + WS_MAGIC).encode()).digest()
        ).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()

        # 升级后接管原始 socket
        conn = self.connection
        session = TerminalBridge(conn, self.state, self.client_address[0])
        session.run()

    # ---------- 快捷命令 POST（供面板按钮调用） ----------
    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/command":
            self._json({"error": "not found"}, 404)
            return

        # token 校验（header 或 query）
        query = parse_qs(parsed.query)
        token = self.headers.get("X-Token") or query.get("token", [""])[0]
        if not security.check_token(token, self.state.token):
            self._json({"error": "unauthorized"}, 401)
            return

        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit() or len(length) > 5 or not 0 < int(length) <= 8192:
            self._json({"error": "invalid size"}, 413)
            return
        length = int(length)
        body = self._read_bytes(length)
        try:
            data = json.loads(body.decode("utf-8"))
            command = data.get("command", "")
        except (ValueError, AttributeError):
            self._json({"error": "invalid json"}, 400)
            return

        # 面板按钮走一次性执行，结果同步返回
        if not isinstance(command, str):
            self._json({"error": "invalid command"}, 400)
            return
        output = self._run_once(command)
        self._json({"output": output})

    def _read_bytes(self, n: int) -> bytes:
        """读取指定长度的请求体。"""
        buf = b""
        while len(buf) < n:
            chunk = self.rfile.read(n - len(buf))
            if not chunk:
                break
            buf += chunk
        return buf

    def _run_once(self, command: str) -> str:
        """一次性执行命令并返回输出（用于面板快捷按钮，非交互命令）。"""
        import subprocess
        try:
            argv = security.validate_command(command, self.state.args.python)
        except security.CommandError as e:
            return f"[安全拦截] {e}"
        full_argv = [self.state.args.python, self.state.args.minibox] + argv
        security.audit("panel", self.client_address[0], command)
        try:
            proc = subprocess.run(
                full_argv, cwd=self.state.args.minibox_dir,
                capture_output=True, text=True, timeout=30,
                env=self._child_env(),
            )
            return (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            return "[超时] 命令执行超过 30 秒，已终止。交互式命令请在终端中运行。"
        except OSError as e:
            return f"[错误] {e}"

    def _child_env(self) -> dict:
        """构造子进程环境变量，继承当前环境并强制无颜色干扰。"""
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["MINIBOX_WEB"] = "1"
        return env


class TerminalBridge:
    """WebSocket 与 PTY 会话之间的桥接器。

    负责：WebSocket 帧收发、消息类型分发、把子进程输出推回前端。
    """

    def __init__(self, conn, state, peer):
        self.conn = conn
        self.state = state
        self.peer = peer
        self.session = None
        self.send_lock = threading.Lock()

    # ---------- WebSocket 帧工具 ----------
    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def _recv_frame(self) -> tuple[int, bytes]:
        """读取一个 WebSocket 数据帧，返回 (opcode, payload)。"""
        head = self._recv_exact(2)
        b1, b2 = head[0], head[1]
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F

        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]

        if not masked or length > 65536 or not b1 & 0x80:
            raise ConnectionError("unsupported frame")
        mask = self._recv_exact(4)
        payload = self._recv_exact(length) if length else b""

        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def _send_frame(self, data: bytes | str, opcode: int = 0x1) -> None:
        """发送一个 WebSocket 数据帧（服务端帧不掩码）。"""
        if isinstance(data, str):
            data = data.encode("utf-8")
        length = len(data)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header += struct.pack("!H", length)
        else:
            header.append(127)
            header += struct.pack("!Q", length)
        with self.send_lock:
            try:
                self.conn.sendall(bytes(header) + data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _send_text(self, text: str) -> None:
        self._send_frame(text, 0x1)

    # ---------- 会话输出回调 ----------
    def _on_output(self, data: bytes) -> None:
        """PTY 子进程有输出时调用， Base64 编码后发给前端（避免二进制破坏帧）。"""
        encoded = base64.b64encode(data).decode("ascii")
        self._send_text(json.dumps({"type": "output", "data": encoded}))

    def _on_exit(self, code: int | None) -> None:
        """子进程退出时通知前端并显示退出码。"""
        self._send_text(json.dumps({"type": "exit", "code": code}))

    # ---------- 主循环 ----------
    def run(self) -> None:
        """处理 WebSocket 消息直到连接关闭。"""
        try:
            while True:
                opcode, payload = self._recv_frame()

                if opcode == 0x8:      # close
                    break
                if opcode == 0x9:      # ping -> pong
                    self._send_frame(payload, 0xA)
                    continue
                if opcode != 0x1:      # 只处理文本帧
                    continue

                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue

                if isinstance(msg, dict):
                    self._dispatch(msg)
        except (ConnectionError, OSError):
            pass
        finally:
            if self.session:
                self.session.close()
                with self.state.lock:
                    self.state.sessions.discard(self.session)
            try:
                self.conn.close()
            except OSError:
                pass

    def _dispatch(self, msg: dict) -> None:
        """根据消息类型分发处理。"""
        mtype = msg.get("type")

        if mtype == "start":
            """启动一个交互式命令会话。"""
            command = msg.get("command", "")
            try:
                argv_tail = security.validate_command(command, self.state.args.python)
            except security.CommandError as e:
                self._send_text(json.dumps({"type": "error", "message": f"[安全拦截] {e}"}))
                return

            full_argv = [self.state.args.python, self.state.args.minibox] + argv_tail
            security.audit("ws", self.peer, command)

            # 若已有会话，先关闭旧的
            if self.session:
                self.session.close()

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["MINIBOX_WEB"] = "1"

            self.session = shell_mod.ShellSession(
                argv=full_argv, env=env, cwd=self.state.args.minibox_dir,
                on_output=self._on_output, on_exit=self._on_exit,
            ).start()
            with self.state.lock:
                self.state.sessions.add(self.session)
            self._send_text(json.dumps({"type": "started", "command": command}))

        elif mtype == "input":
            """用户在终端里敲的输入（含方向键等控制序列）。"""
            if self.session:
                self.session.write(msg.get("data", ""))

        elif mtype == "resize":
            """终端窗口尺寸变化。"""
            if self.session:
                self.session.resize(msg.get("rows", 24), msg.get("cols", 80))

        elif mtype == "signal":
            """Ctrl+C 等信号。"""
            if self.session:
                import signal
                self.session.signal(getattr(signal, msg.get("sig", "SIGINT"), signal.SIGINT))

        elif mtype == "ping":
            self._send_text(json.dumps({"type": "pong"}))


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    p = argparse.ArgumentParser(
        description="MiniBox Web 控制台：用网页终端真实操作 MiniBox 容器运行时",
    )
    p.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost"],
                   help="仅本机回环地址")
    p.add_argument("--port", type=int, default=8080, help="监听端口，默认 8080")
    p.add_argument("--token", default=None,
                   help="访问令牌；不指定则启动时随机生成并打印")
    p.add_argument("--minibox", default="minibox.py",
                   help="minibox.py 路径（相对于 --minibox-dir 或绝对路径）")
    p.add_argument("--minibox-dir", default=None,
                   help="MiniBox 项目根目录，默认本项目的上一级目录")
    p.add_argument("--python", default=sys.executable,
                   help="Python 解释器路径，默认当前解释器")
    p.add_argument("--web-dir", default=None,
                   help="前端静态文件目录，默认本包上级的 web/ 目录")
    p.add_argument("--no-browser", action="store_true",
                   help="不自动打开浏览器")
    return p


def main(argv: list[str] | None = None) -> None:
    """服务入口：解析参数、检查环境、启动 HTTP 服务。"""
    args = build_parser().parse_args(argv)

    # 推导默认路径（兼容两种布局）：
    #   布局 A 独立：MiniBoxWeb/minibox_web → minibox.py 在 MiniBoxWeb 的上一级
    #   布局 B 整合：MiniBox/minibox_web    → minibox.py 就在 MiniBox 本级
    # 用「minibox.py 是否存在」自动探测，避免写死相对层级。
    pkg_dir = os.path.dirname(os.path.abspath(__file__))          # .../minibox_web
    root_dir = os.path.dirname(pkg_dir)                            # .../MiniBoxWeb 或 .../MiniBox
    if args.minibox_dir is None:
        if os.path.isfile(os.path.join(root_dir, "minibox.py")):
            args.minibox_dir = root_dir                            # 布局 B：整合版
        else:
            args.minibox_dir = os.path.dirname(root_dir)           # 布局 A：独立版
    args.minibox_dir = os.path.abspath(args.minibox_dir)
    if args.web_dir is None:
        # web 目录始终与 minibox_web 同级
        args.web_dir = os.path.join(root_dir, "web")
        if not os.path.isdir(args.web_dir):
            args.web_dir = os.path.join(args.minibox_dir, "web")
    args.web_dir = os.path.abspath(args.web_dir)

    # 解析 minibox.py 路径
    if os.path.isabs(args.minibox):
        args.minibox = os.path.abspath(args.minibox)
    else:
        args.minibox = os.path.join(args.minibox_dir, args.minibox)

    # 关键检查：必须 root 才能执行 namespace/cgroup 操作
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        sys.stderr.write(
            "[警告] 当前不是 root 用户。MiniBox 需要 root 权限才能创建 namespace/cgroup。\n"
            "       终端可以连接，但 run 等命令会失败。请使用 sudo 启动本服务。\n"
        )

    state = ServerState(args)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.app_state = state

    url = f"http://{args.host}:{args.port}/?token={state.token}"
    print("=" * 60, flush=True)
    print("  MiniBox Web 控制台已启动", flush=True)
    print("=" * 60, flush=True)
    print(f"  访问地址: {url}", flush=True)
    print(f"  访问令牌: {state.token}", flush=True)
    print(f"  MiniBox  : {args.minibox}", flush=True)
    print(f"  状态目录 : {os.environ.get('MINIBOX_HOME', '/var/lib/minibox')}", flush=True)
    print("  提示: 请妥善保管令牌；本服务以 root 运行，勿暴露公网。", flush=True)
    print("=" * 60, flush=True)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] 正在关闭服务...", flush=True)
    finally:
        with state.lock:
            for session in list(state.sessions):
                session.close()
        server.server_close()


if __name__ == "__main__":
    main()
