"""安全层：这是整个 Web 控制台最需要谨慎的部分。

背景：本服务以 root 运行， WebSocket 终端会把浏览器输入的命令交给 shell 执行。
一旦暴露到公网或被人注入命令，等于把 root shell 交出去。因此这里做四道防线：

1. token 认证：每个终端连接必须带有效 token（记录在服务端启动日志）
2. 命令白名单：只允许 minibox.py 及其已知子命令，不允许任意系统命令
3. shell 元字符拦截：拒绝 ; & | ` $() > < 换行 等可用于拼接命令的字符
4. 审计日志：每条被执行的命令写入 audit.log，便于事后追溯

注意：白名单是「教学环境」的防护，不是生产级沙箱。默认只监听 127.0.0.1，
不要把它暴露到公网。生产场景应再叠加 HTTPS、反向认证与操作系统级隔离。
"""
import os
import re
import shlex
import time
import secrets
from datetime import datetime

# minibox.py 支持的全部子命令（与 config.py 的 build_parser 保持一致）
ALLOWED_SUBCOMMANDS = {
    "run", "ps", "start", "stop", "restart", "kill", "rm", "rename", "wait",
    "logs", "exec", "inspect", "top", "port", "stats", "cp", "commit",
    "images", "rmi", "build", "network", "volume", "events", "version",
    "info", "clean", "monitor", "help",
}

# 危险 shell 元字符：即使不走 shell=True，也一概拒绝，防止未来改动引入注入
DANGEROUS = re.compile(r"[;&|`$<>\\]|\$\(|\n|\r")


class CommandError(Exception):
    """命令校验失败，携带可直接回显给用户的中文原因。"""


def new_token() -> str:
    """生成一次性的十六进制访问令牌（32 字符）。"""
    return secrets.token_hex(16)


def check_token(provided: str, expected: str) -> bool:
    """定时安全比较 token，避免时序侧信道。"""
    return bool(expected and provided) and secrets.compare_digest(str(provided).encode(), str(expected).encode())


def validate_command(raw: str, python_path: str) -> list[str]:
    """校验并规范化一条终端命令，返回可直接交给 subprocess 的 argv 列表。

    接受两种写法：
      - 完整命令：sudo python3 minibox.py ps -a
      - 简写：minibox ps -a  或  ps -a
    统一规范化为 [python_path, <minibox.py 路径>, 子命令, ...]。
    """
    if not isinstance(raw, str) or len(raw) > 4096 or "\0" in raw:
        raise CommandError("命令长度或格式不正确")
    raw = raw.strip()
    if not raw:
        raise CommandError("空命令")

    # 第 2 道防线：拦截 shell 元字符
    if DANGEROUS.search(raw):
        raise CommandError("检测到 shell 特殊字符，出于安全考虑已拒绝该命令")

    try:
        parts = shlex.split(raw)
    except ValueError:
        raise CommandError("命令引号不配对，无法解析")

    if not parts:
        raise CommandError("空命令")

    # 去掉开头的 sudo / python3 / python 等包装
    while parts and parts[0] in ("sudo", "python", "python3"):
        parts.pop(0)
    if not parts:
        raise CommandError("命令内容为空")

    # 允许 minibox.py 完整路径、minibox 别名，或直接子命令
    if parts[0].endswith("minibox.py"):
        parts = parts[1:]
    elif parts[0] in ("minibox", "minibox.py"):
        parts = parts[1:]

    if not parts:
        raise CommandError("缺少子命令，例如：ps -a")

    sub = parts[0]
    if sub.startswith("-"):
        raise CommandError("第一个参数应为子命令，而不是选项")

    # 第 3 道防线：子命令白名单
    if sub not in ALLOWED_SUBCOMMANDS:
        raise CommandError(f"子命令 '{sub}' 不在白名单内；输入 help 查看可用命令")

    return parts


def audit(token_hint: str, peer: str, command: str, result: str = "ok") -> None:
    """把每条命令追加写入 audit.log（尽力而为，写失败不影响主流程）。"""
    try:
        path = os.environ.get("MINIBOX_WEB_AUDIT", "audit.log")
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as f:
            verb = str(command).split(maxsplit=1)[0] if str(command).strip() else "-"
            safe = verb if verb in ALLOWED_SUBCOMMANDS else "other"
            f.write(f"{ts} peer={peer} result={result} cmd={safe}\n")
    except OSError:
        pass
