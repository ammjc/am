"""MiniBox 公网中继服务（Relay）。

=============================================================================
为什么需要它？
=============================================================================
MiniBox 的终端必须在「有 root、支持 namespace/cgroup 的 Linux」上才能真跑容器。
而云端发布沙箱只有普通 HTTP 能力，没有 root，直接把 Web 控制台丢上去，
run 命令一定失败 —— 那就是没有意义的展示品。

本中继把两件事分开：
  1. 云端 relay（本文件，跑在公网沙箱，无需 root）：
     - 托管网页前端，任何人打开网址即可看到控制台
     - 提供只读 REST API（数据来自 agent 上报的缓存）
     - 提供两类 WebSocket：浏览器终端 + 本地 agent
  2. 本地 agent（agent.py，跑在用户自己的 root Linux/WSL）：
     - 主动「出站」连接 relay（不需要公网 IP、端口映射、cloudflared 账号）
     - 收到浏览器输入，在本地真实执行 minibox 命令，把 PTY 输出回传

数据流向：
  浏览器 ──命令──> relay ──命令──> agent ──> 本机 root MiniBox（真容器）
  浏览器 <──输出── relay <──输出── agent <── 本机 PTY

这样公网网址是真的、终端是真的、容器是真的；用户机器上只多跑一条 agent 命令。
=============================================================================
"""
import os
import sys
import json
import base64
import hashlib
import struct
import socket
import threading
import time
import secrets
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# =============================================================================
# WebSocket 连接封装：把帧收发、线程安全发送、存活标记集中管理
# =============================================================================
class WSConn:
    """一条 WebSocket 连接的底层封装。

    - recv_frame：阻塞读一帧，返回 (opcode, payload)；连接关闭返回 (0, b'')
    - send_json：加锁发送一条 JSON 文本帧（多个线程可能同时写，如输出 + 心跳）
    """

    def __init__(self, conn, peer: str):
        self.conn = conn
        self.peer = peer
        self.send_lock = threading.Lock()
        self.alive = True

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv_frame(self) -> tuple[int, bytes]:
        """读取一个 WebSocket 数据帧。socket 超时向上抛出，由调用方处理心跳。"""
        head = self._recv_exact(2)
        b1, b2 = head[0], head[1]
        opcode = b1 & 0x0F
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if (b2 & 0x80) else None
        payload = self._recv_exact(length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def send_frame(self, data: bytes | str, opcode: int = 0x1) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        n = len(data)
        header = bytearray([0x80 | opcode])
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header += struct.pack("!H", n)
        else:
            header.append(127)
            header += struct.pack("!Q", n)
        with self.send_lock:
            try:
                self.conn.sendall(bytes(header) + data)
            except OSError:
                self.alive = False

    def send_json(self, obj: dict) -> None:
        self.send_frame(json.dumps(obj, ensure_ascii=False), 0x1)

    def close(self) -> None:
        self.alive = False
        try:
            self.conn.close()
        except OSError:
            pass


# =============================================================================
# 全局状态：管理在线 agent、浏览器会话、agent 上报的状态缓存
# =============================================================================
class AppState:
    """跨连接共享的状态。

    - primary_agent：当前主执行器（最近 hello 的 agent）；命令只发给它
    - browsers：session id -> 浏览器 WebSocket 连接
    - state_cache：agent 上报的容器/镜像/事件/主机信息，供 REST API 读取
    - sessions：session id -> 最近执行的命令，便于面板展示
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.primary_agent = None          # type: WSConn | None
        self.agents: set[WSConn] = set()
        self.browsers: dict[str, WSConn] = {}
        self.state_cache: dict = {
            "info": {},
            "containers": [],
            "images": [],
            "events": [],
            "agent_online": False,
            "agent_name": "",
            "updated_at": 0,
        }

    # ---------- agent 注册 / 注销 ----------
    def register_agent(self, ws: WSConn) -> None:
        with self.lock:
            self.agents.add(ws)
            self.primary_agent = ws
            self.state_cache["agent_online"] = True

    def unregister_agent(self, ws: WSConn) -> None:
        with self.lock:
            self.agents.discard(ws)
            if self.primary_agent is ws:
                self.primary_agent = next(iter(self.agents), None)
            if not self.agents:
                self.state_cache["agent_online"] = False

    # ---------- 浏览器会话 ----------
    def add_browser(self, sid: str, ws: WSConn) -> None:
        with self.lock:
            self.browsers[sid] = ws

    def remove_browser(self, sid: str) -> None:
        with self.lock:
            self.browsers.pop(sid, None)

    def browser_conn(self, sid: str) -> WSConn | None:
        with self.lock:
            return self.browsers.get(sid)

    # ---------- 消息路由 ----------
    def send_to_agent(self, msg: dict) -> bool:
        """把浏览器消息转发给主 agent。返回是否成功投递。"""
        with self.lock:
            agent = self.primary_agent
        if agent is None or not agent.alive:
            return False
        agent.send_json(msg)
        return True

    def send_to_browser(self, sid: str, msg: dict) -> bool:
        """把 agent 输出按 session 转发给对应浏览器。"""
        ws = self.browser_conn(sid)
        if ws is None or not ws.alive:
            return False
        ws.send_json(msg)
        return True

    def broadcast_status(self) -> None:
        """向所有浏览器广播 agent 在线状态（上线/掉线时调用）。"""
        with self.lock:
            msg = {"type": "status",
                   "agent_online": self.state_cache["agent_online"],
                   "agent_name": self.state_cache.get("agent_name", "")}
            targets = list(self.browsers.values())
        for ws in targets:
            ws.send_json(msg)

    def update_state(self, data: dict, agent_name: str = "") -> None:
        with self.lock:
            for k in ("info", "containers", "images", "events"):
                if k in data and isinstance(data[k], list if k != "info" else dict):
                    self.state_cache[k] = data[k]
            if agent_name:
                self.state_cache["agent_name"] = agent_name
            self.state_cache["agent_online"] = True
            self.state_cache["updated_at"] = int(time.time())

    # ---------- REST API 快照 ----------
    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.state_cache)


STATE = AppState()


# =============================================================================
# HTTP 请求处理器：静态文件 + REST API + WebSocket 升级
# =============================================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "MiniBoxRelay/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def web_dir(self) -> str:
        return self.server.web_dir  # type: ignore[attr-defined]

    # ---------- 响应工具 ----------
    def _send(self, code: int, body: bytes | str,
              ctype: str = "text/plain; charset=utf-8", close: bool = False) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _json(self, data: dict, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False),
                   "application/json; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[relay] %s - %s\n" % (self.address_string(), fmt % args))

    # ---------- GET ----------
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/ws":
            self._handle_ws(query)
            return
        if path.startswith("/api/"):
            self._handle_api(path)
            return
        self._serve_static(path)

    def _handle_api(self, path: str) -> None:
        snap = STATE.snapshot()
        if path == "/api/health":
            self._json({"ok": True, "service": "minibox-relay",
                        "agent_online": snap["agent_online"]})
        elif path == "/api/info":
            info = dict(snap["info"])
            info["agent_online"] = snap["agent_online"]
            info["agent_name"] = snap.get("agent_name", "")
            info["updated_at"] = snap.get("updated_at", 0)
            self._json(info)
        elif path == "/api/containers":
            self._json({"containers": snap["containers"]})
        elif path == "/api/images":
            self._json({"images": snap["images"]})
        elif path == "/api/events":
            self._json({"events": snap["events"]})
        else:
            self._json({"error": "not found"}, 404)

    def _serve_static(self, path: str) -> None:
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        base = os.path.abspath(self.web_dir)
        target = os.path.abspath(os.path.join(base, rel))
        if not (target == base or target.startswith(base + os.sep)):
            self._send(403, "Forbidden", close=True)
            return
        if not os.path.isfile(target):
            self._send(404, "Not Found", close=True)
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
            self._send(200, f.read(), ctype, close=True)

    # ---------- WebSocket 升级 ----------
    def _handle_ws(self, query: dict) -> None:
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self._send(400, "Missing Sec-WebSocket-Key", close=True)
            return
        accept = base64.b64encode(
            hashlib.sha1((key + WS_MAGIC).encode()).digest()
        ).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()

        ws = WSConn(self.connection, self.client_address[0])
        role = query.get("role", ["browser"])[0]
        if role == "agent":
            bridge = AgentBridge(ws)
        else:
            sid = query.get("session", [""])[0] or secrets.token_hex(8)
            bridge = BrowserBridge(ws, sid)
        bridge.run()


# =============================================================================
# Agent 桥：处理本地执行器的连接
# =============================================================================
class AgentBridge:
    """与本地 agent 的 WebSocket 会话。

    接收 agent 上报的 state / output / started / exit / error：
      - state  -> 更新缓存，供 REST API 与面板读取
      - output 等 -> 按 session 转发给对应浏览器终端
    同时定期发 ping 保活。
    """

    def __init__(self, ws: WSConn):
        self.ws = ws
        self.name = ""
        self.last_beat = time.time()

    def run(self) -> None:
        STATE.register_agent(self.ws)
        STATE.broadcast_status()
        # 刚连上时把当前状态推给所有浏览器，让面板立刻刷新
        snap = STATE.snapshot()
        for sid, bws in list(STATE.browsers.items()):
            bws.send_json({"type": "status", "agent_online": True,
                           "agent_name": snap.get("agent_name", "")})
        self.ws.conn.settimeout(1.0)
        try:
            while self.ws.alive:
                try:
                    opcode, payload = self.ws.recv_frame()
                except socket.timeout:
                    if time.time() - self.last_beat > 20:
                        self.ws.send_json({"type": "ping"})
                        self.last_beat = time.time()
                    continue
                except (ConnectionError, OSError):
                    break
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    self.ws.send_frame(payload, 0xA)
                    continue
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                self._dispatch(msg)
        finally:
            STATE.unregister_agent(self.ws)
            STATE.broadcast_status()
            self.ws.close()

    def _dispatch(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "hello":
            self.name = str(msg.get("name", ""))[:80]
            STATE.update_state({}, agent_name=self.name)
        elif mtype == "state":
            STATE.update_state(msg.get("data", {}), agent_name=self.name)
        elif mtype == "pong":
            self.last_beat = time.time()
        elif mtype in ("output", "started", "exit", "error"):
            sid = str(msg.get("session", ""))
            if sid:
                STATE.send_to_browser(sid, msg)
        # agent 也可能回 ping，忽略即可


# =============================================================================
# 浏览器桥：处理网页终端的连接
# =============================================================================
class BrowserBridge:
    """与浏览器终端的 WebSocket 会话。

    收到浏览器的 start/input/resize/signal，加上 session 后转发给主 agent；
    定期发 ping 保活；保活期间也会收到 agent 推来的消息（由 agent 线程写本连接）。
    """

    def __init__(self, ws: WSConn, sid: str):
        self.ws = ws
        self.sid = sid
        self.last_beat = time.time()

    def run(self) -> None:
        STATE.add_browser(self.sid, self.ws)
        # 连上就告知 agent 是否在线，前端据此显示引导文案
        snap = STATE.snapshot()
        self.ws.send_json({"type": "status",
                           "agent_online": snap["agent_online"],
                           "agent_name": snap.get("agent_name", "")})
        self.ws.conn.settimeout(1.0)
        try:
            while self.ws.alive:
                try:
                    opcode, payload = self.ws.recv_frame()
                except socket.timeout:
                    if time.time() - self.last_beat > 20:
                        self.ws.send_json({"type": "ping"})
                        self.last_beat = time.time()
                    continue
                except (ConnectionError, OSError):
                    break
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    self.ws.send_frame(payload, 0xA)
                    continue
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                self._dispatch(msg)
        finally:
            STATE.remove_browser(self.sid)
            self.ws.close()

    def _dispatch(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "ping":
            self.last_beat = time.time()
            self.ws.send_json({"type": "pong"})
            return
        if mtype in ("start", "input", "resize", "signal"):
            forward = dict(msg)
            forward["session"] = self.sid
            ok = STATE.send_to_agent(forward)
            if not ok and mtype == "start":
                self.ws.send_json({
                    "type": "error",
                    "message": "[未连接执行器] 还没有本地 agent 连上本中继。请在你的 root Linux / WSL 上运行 agent.py（页面右上角可一键复制命令）。",
                })


# =============================================================================
# 启动入口
# =============================================================================
def build_web_dir() -> str:
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    web = os.path.join(pkg_dir, "web")
    return web if os.path.isdir(web) else pkg_dir


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.web_dir = build_web_dir()  # type: ignore[attr-defined]
    print("MiniBox relay listening on %s:%d" % (host, port), flush=True)
    print("web_dir:", server.web_dir, flush=True)  # type: ignore[attr-defined]
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
