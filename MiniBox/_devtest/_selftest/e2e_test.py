"""relay 端到端链路测试（本地自测用）。

模拟：1 个 agent 连入 -> 1 个浏览器连入 -> 浏览器发命令 -> agent 收到 ->
agent 回传输出 -> 浏览器收到输出。全链路用真实 WebSocket 帧。
"""
import sys
import time
import threading

# 复用 agent.py 里的 WSClient（标准库实现，支持收发 JSON）
sys.path.insert(0, "C:/Users/Tim/Desktop/MiniBox")
from agent import WSClient  # noqa: E402

RELAY = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:18081/ws"

received_by_browser = []
received_by_agent = []


def agent_thread():
    ws = WSClient(RELAY, "testkey")
    ws.connect()
    ws.send_json({"type": "hello", "name": "e2e-fake-agent"})
    deadline = time.time() + 12
    while time.time() < deadline and ws.connected:
        try:
            op, payload = ws.recv_frame()
        except Exception:
            continue
        if op != 1:
            continue
        import json
        msg = json.loads(payload.decode())
        if msg.get("type") == "start":
            received_by_agent.append(msg)
            # 模拟 PTY 输出
            ws.send_json({"type": "output", "session": msg["session"],
                          "data": "UחדVNU=".encode().decode() if False else
                          __import__("base64").b64encode(b"HELLO-FROM-AGENT\n").decode()})
            ws.send_json({"type": "exit", "session": msg["session"], "code": 0})
    ws.close()


def browser_thread():
    # 等 agent 先连上
    time.sleep(0.6)
    ws = WSClient(RELAY, "unused", role="browser", session="e2e-session-001")
    ws.connect()
    time.sleep(0.3)
    ws.send_json({"type": "start", "command": "ps -a"})
    deadline = time.time() + 10
    while time.time() < deadline and ws.connected:
        try:
            op, payload = ws.recv_frame()
        except Exception:
            continue
        if op != 1:
            continue
        import json
        msg = json.loads(payload.decode())
        received_by_browser.append(msg)
        if msg.get("type") == "exit":
            break
    ws.close()


ta = threading.Thread(target=agent_thread, daemon=True)
tb = threading.Thread(target=browser_thread, daemon=True)
ta.start()
tb.start()
ta.join(15)
tb.join(15)

print("=== agent 收到的消息 ===")
for m in received_by_agent:
    print(" ", m)
print("=== browser 收到的消息 ===")
for m in received_by_browser:
    print(" ", m)

ok_agent = any(m.get("type") == "start" and m.get("command") == "ps -a" for m in received_by_agent)
ok_browser = any(m.get("type") == "output" and "HELLO-FROM-AGENT" in
                 __import__("base64").b64decode(m.get("data", "")).decode(errors="replace")
                 for m in received_by_browser)
print("RESULT:", "PASS" if (ok_agent and ok_browser) else "FAIL")
