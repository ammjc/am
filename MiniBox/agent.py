"""MiniBox 本地执行器（Agent）—— 在你自己的 root Linux / WSL 上运行。

=============================================================================
它解决什么问题？
=============================================================================
云端 relay 没有 root，无法真跑容器；但它有公网网址，任何人都能打开。
本 agent 跑在你自己的机器上（有 root、namespace、cgroup），主动「出站」
连接云端 relay —— 因此你不需要公网 IP、不需要端口映射、不需要 cloudflared。

启动后：
  浏览器终端输入 ──> relay ──> 本 agent ──> 本机 python3 minibox.py（root 真执行）
  本机 PTY 输出   ──> relay ──> 浏览器终端显示

用法：
  sudo python3 agent.py --relay wss://你的域名/ws --agent-key <密钥>

依赖：仅 Python 标准库；复用同目录下的 minibox_web 安全层与 PTY 层。
=============================================================================
"""
import os
import sys
import ssl
import json
import time
import base64
import socket
import secrets
import struct
import threading
import argparse
import platform
from urllib.parse import urlparse, urlencode

# 复用项目内已有的成熟模块：命令白名单校验 + PTY 会话管理 + 状态读取
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from minibox_web import security as sec      # noqa: E402
from minibox_web import shell as shell_mod   # noqa: E402
from minibox_web import state_reader as sr   # noqa: E402


# =============================================================================
# 最小 WebSocket 客户端（标准库实现，支持 ws:// 与 wss://）
# =============================================================================
class WSClient:
    """手写 WebSocket 客户端。

    之所以不用第三方库：保证在纯净的 Ubuntu/WSL 上「装好 Python 就能跑」。
    支持心跳 ping/pong、自动分片读取、线程安全发送。
    """

    def __init__(self, url: str, agent_key: str, role: str = "agent",
                 session: str | None = None):
        self.url = url
        self.agent_key = agent_key
        self.role = role            # agent 或 browser（browser 仅用于本地端到端自测）
        self.session = session
        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.connected = False

    def connect(self) -> None:
        u = urlparse(self.url)
        scheme = u.scheme
        host = u.hostname
        if not host:
            raise ValueError("relay 地址缺少主机名")
        default_port = 443 if scheme == "wss" else 80
        port = u.port or default_port
        authority = host if port == default_port else "%s:%d" % (host, port)

        # 把 agent_key 与角色写进查询参数（网关只认 sharecode，其余参数透传到 relay）
        query = dict(
            (k, v[-1]) for k, v in
            __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(u.query).items()
        )
        query.update({"role": self.role, "agent_key": self.agent_key})
        if self.session:
            query["session"] = self.session
        path = u.path or "/"
        path += ("&" if "?" in path else "?") + urlencode(query)

        print("[agent] 连接 %s:%d%s ..." % (host, port, path), flush=True)
        raw = socket.create_connection((host, port), timeout=15)
        if scheme == "wss":
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw, server_hostname=host)
        else:
            self.sock = raw
        self.sock.settimeout(15)

        key = base64.b64encode(secrets.token_bytes(16)).decode()
        origin = ("https" if scheme == "wss" else "http") + "://" + authority
        req = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s\r\n"
            "Origin: %s\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ) % (path, authority, origin, key)
        self.sock.sendall(req.encode("utf-8"))

        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            resp += chunk
        head = resp.decode("utf-8", "replace").split("\r\n")[0]
        if "101" not in head:
            raise ConnectionError("WebSocket 握手失败: %s" % head)
        self.connected = True
        self.sock.settimeout(1.0)
        print("[agent] 已连接 relay", flush=True)

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        assert self.sock is not None
        while len(buf) < n:
            c = self.sock.recv(n - len(buf))
            if not c:
                raise ConnectionError("closed")
            buf += c
        return buf

    def recv_frame(self) -> tuple[int, bytes]:
        head = self._recv_exact(2)
        opcode = head[0] & 0x0F
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if (head[1] & 0x80) else None
        payload = self._recv_exact(length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def send_json(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        mask = secrets.token_bytes(4)
        n = len(data)
        hdr = bytearray([0x81])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack("!H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack("!Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self.send_lock:
            if self.sock:
                try:
                    self.sock.sendall(bytes(hdr) + mask + masked)
                except OSError:
                    self.connected = False

    def close(self) -> None:
        self.connected = False
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass


# =============================================================================
# 会话管理：每个浏览器 session 对应一个本地 PTY 进程
# =============================================================================
class Session:
    """一个浏览器终端会话在本地的 PTY 进程封装。"""

    def __init__(self, ws: WSClient, sid: str, argv: list[str],
                 minibox_dir: str):
        self.ws = ws
        self.sid = sid
        self.argv = argv
        self.process = None
        self._closed = False

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["MINIBOX_WEB"] = "1"

        def on_output(data: bytes) -> None:
            ws.send_json({"type": "output", "session": sid,
                          "data": base64.b64encode(data).decode("ascii")})

        def on_exit(code) -> None:
            ws.send_json({"type": "exit", "session": sid, "code": code})

        self.process = shell_mod.ShellSession(
            argv=argv, env=env, cwd=minibox_dir,
            on_output=on_output, on_exit=on_exit,
        ).start()

    def write(self, data: str) -> None:
        if self.process:
            self.process.write(data)

    def resize(self, rows: int, cols: int) -> None:
        if self.process:
            self.process.resize(rows, cols)

    def signal(self, sig_name: str) -> None:
        if self.process:
            import signal
            self.process.signal(getattr(signal, sig_name, signal.SIGINT))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process:
            self.process.close()


class Agent:
    """执行器主体：维护 WebSocket 连接与所有本地 PTY 会话。"""

    def __init__(self, args):
        self.args = args
        self.ws = WSClient(args.relay, args.agent_key)
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()
        self.state_thread = None

    # ---------- 状态上报 ----------
    def _collect_state(self) -> dict:
        return {
            "info": sr.host_info(),
            "containers": sr.list_containers(),
            "images": sr.list_images(),
            "events": sr.list_events(),
        }

    def _state_loop(self) -> None:
        while self.ws.connected:
            try:
                self.ws.send_json({"type": "state", "data": self._collect_state()})
            except Exception as e:  # noqa: BLE001 - 上报失败不应终止 agent
                sys.stderr.write("[agent] 状态上报失败: %s\n" % e)
            time.sleep(3)

    # ---------- 消息处理 ----------
    def _handle(self, msg: dict) -> None:
        mtype = msg.get("type")
        sid = str(msg.get("session", ""))

        if mtype == "ping":
            self.ws.send_json({"type": "pong"})
            return
        if mtype == "status":
            # relay 主动推来的状态，纯展示，忽略
            return
        if mtype == "start":
            command = msg.get("command", "")
            try:
                argv_tail = sec.validate_command(command, self.args.python)
            except sec.CommandError as e:
                self.ws.send_json({"type": "error", "session": sid,
                                   "message": "[安全拦截] %s" % e})
                return
            full_argv = [self.args.python, self.args.minibox] + argv_tail
            sec.audit("agent", self.args.agent_key[:8], command)

            with self.lock:
                if sid in self.sessions:
                    self.sessions[sid].close()
                self.sessions[sid] = Session(self.ws, sid, full_argv,
                                             self.args.minibox_dir)
            self.ws.send_json({"type": "started", "session": sid,
                               "command": command})
        elif mtype == "input" and sid:
            with self.lock:
                sess = self.sessions.get(sid)
            if sess:
                sess.write(msg.get("data", ""))
        elif mtype == "resize" and sid:
            with self.lock:
                sess = self.sessions.get(sid)
            if sess:
                sess.resize(msg.get("rows", 24), msg.get("cols", 80))
        elif mtype == "signal" and sid:
            with self.lock:
                sess = self.sessions.get(sid)
            if sess:
                sess.signal(msg.get("sig", "SIGINT"))

    # ---------- 主循环 ----------
    def run(self) -> None:
        while True:
            try:
                self.ws.connect()
                name = "%s@%s" % (platform.node(), platform.system())
                self.ws.send_json({"type": "hello", "name": name})
                self.ws.send_json({"type": "state", "data": self._collect_state()})
                self.state_thread = threading.Thread(target=self._state_loop,
                                                     daemon=True)
                self.state_thread.start()
                while self.ws.connected:
                    try:
                        opcode, payload = self.ws.recv_frame()
                    except socket.timeout:
                        continue
                    except (ConnectionError, OSError):
                        break
                    if opcode == 0x8:
                        break
                    if opcode == 0x9:
                        # 回 pong（简化：直接发一条 JSON pong 也可）
                        continue
                    if opcode != 0x1:
                        continue
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    self._handle(msg)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write("[agent] 连接异常: %s\n" % e)
            finally:
                with self.lock:
                    for sess in list(self.sessions.values()):
                        sess.close()
                    self.sessions.clear()
                self.ws.close()
            print("[agent] 断线，3 秒后重连…", flush=True)
            time.sleep(3)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MiniBox 本地执行器")
    p.add_argument("--relay", required=True,
                   help="relay 的 WebSocket 地址，例如 wss://xxx/ws?sharecode=...")
    p.add_argument("--agent-key", default=None,
                   help="执行器密钥；不填则随机生成并打印")
    p.add_argument("--python", default=sys.executable, help="Python 解释器路径")
    p.add_argument("--minibox", default="minibox.py", help="minibox.py 路径")
    p.add_argument("--minibox-dir", default=None, help="MiniBox 项目根目录")
    return p


def main() -> None:
    args = build_parser().parse_args()
    args.agent_key = args.agent_key or sec.new_token()

    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    if args.minibox_dir is None:
        args.minibox_dir = pkg_dir
    args.minibox_dir = os.path.abspath(args.minibox_dir)
    if not os.path.isabs(args.minibox):
        args.minibox = os.path.join(args.minibox_dir, args.minibox)

    if hasattr(os, "geteuid") and os.geteuid() != 0:
        sys.stderr.write("[警告] 当前不是 root，namespace/cgroup 操作会失败。请用 sudo 启动。\n")

    print("=" * 60, flush=True)
    print("  MiniBox 本地执行器", flush=True)
    print("=" * 60, flush=True)
    print("  relay      :", args.relay, flush=True)
    print("  agent key  :", args.agent_key, flush=True)
    print("  minibox    :", args.minibox, flush=True)
    print("=" * 60, flush=True)

    Agent(args).run()


if __name__ == "__main__":
    main()
