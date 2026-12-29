"""WebSocket 能力探针客户端（仅用标准库，支持 ws:// 与 wss://）。

用法：
    python3 ws_probe_client.py ws://127.0.0.1:18080/ws
    python3 ws_probe_client.py wss://xxx.example.com/ws

连接后发送一帧文本 "hello"，打印收到的第一帧，用于判断网关是否透传 WebSocket。
"""
import os
import sys
import ssl
import base64
import socket
import struct
from urllib.parse import urlparse


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            raise ConnectionError("closed")
        buf += c
    return buf


def send_text(sock, text):
    data = text.encode("utf-8")
    mask = os.urandom(4)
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
    sock.sendall(bytes(hdr) + mask + masked)


def recv_frame(sock):
    head = recv_exact(sock, 2)
    opcode = head[0] & 0x0F
    ln = head[1] & 0x7F
    if ln == 126:
        ln = struct.unpack("!H", recv_exact(sock, 2))[0]
    elif ln == 127:
        ln = struct.unpack("!Q", recv_exact(sock, 8))[0]
    if head[1] & 0x80:
        mask = recv_exact(sock, 4)
    else:
        mask = None
    payload = recv_exact(sock, ln) if ln else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def probe(url):
    u = urlparse(url)
    host = u.hostname
    port = u.port or (443 if u.scheme == "wss" else 80)
    path = u.path or "/"
    print("connecting %s:%d%s ..." % (host, port, path))
    raw = socket.create_connection((host, port), timeout=15)
    if u.scheme == "wss":
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw, server_hostname=host)
    else:
        sock = raw
    sock.settimeout(15)
    key = base64.b64encode(os.urandom(16)).decode()
    scheme = "https" if u.scheme == "wss" else "http"
    default_port = 443 if u.scheme == "wss" else 80
    authority = host if port == default_port else "%s:%d" % (host, port)
    origin = "%s://%s" % (scheme, authority)
    req = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "Origin: %s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n"
    ) % (path, authority, origin, key)
    sock.sendall(req.encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(1)
        if not chunk:
            break
        resp += chunk
    head = resp.decode("utf-8", "replace")
    print("--- handshake response ---")
    print(head.strip())
    print("--------------------------")
    if "101" not in head.split("\r\n")[0]:
        print("RESULT: FAIL - no 101 Switching Protocols")
        sock.close()
        return False
    send_text(sock, "hello")
    opcode, payload = recv_frame(sock)
    print("recv frame opcode=%s payload=%r" % (opcode, payload[:200]))
    ok = b"echo:hello" in payload
    print("RESULT: %s" % ("PASS - websocket echoes work" if ok else "PARTIAL - 101 but echo mismatch"))
    sock.close()
    return ok


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:18080/ws"
    probe(url)
