"""通用辅助：统一日志格式 + 健壮的进程存活判断。

进程判断放在这里供 runtime 与 Web 状态面板共用，避免两处各写一份、
且都只靠 kill(pid, 0) 而误判僵尸进程与 PID 复用。
"""
import os
import sys


def log_info(msg: str) -> None:
    """普通信息，输出到 stdout，带 [minibox] 前缀并立即刷新。"""
    print(f"[minibox] {msg}", flush=True)


def log_err(msg: str) -> None:
    """错误信息，输出到 stderr，带 [minibox] ERROR 前缀。"""
    print(f"[minibox] ERROR: {msg}", file=sys.stderr, flush=True)


def read_proc_stat(pid: int) -> tuple[str, int] | None:
    """读取 /proc/<pid>/stat 的进程状态与启动时刻（clock ticks）。

    只取需要的两个字段：state（第 3 字段）与 starttime（第 22 字段）。
    comm 字段可能含空格和括号，故从最后一个 ')' 之后开始切分。
    非 Linux 或进程已消失时返回 None。

    Args:
        pid: 目标进程号

    Returns:
        (状态字符, 启动 ticks)，读取失败返回 None
    """
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8") as f:
            data = f.read()
        rest = data[data.rfind(")") + 2:].split()
        return rest[0], int(rest[19])  # rest[0] 对应第 3 字段，rest[19] 对应第 22 字段
    except (OSError, ValueError, IndexError):
        return None


def is_pid_alive(pid: int | None, start_ticks: int | None = None) -> bool:
    """健壮判断进程是否真的在运行。

    相比单纯的 kill(pid, 0)，这里修复两个真实隐患：
      1. 僵尸进程：kill(pid, 0) 对僵尸仍成功，但容器其实已退出；
      2. PID 复用：记录了启动 ticks 后，可识别「原进程退出、PID 被别的进程占用」。

    Args:
        pid: 进程号，为空返回 False
        start_ticks: 创建容器时记录的启动 ticks；旧记录无此字段时跳过复用校验

    Returns:
        进程确实在运行返回 True
    """
    if type(pid) is not int or pid <= 0:
        return False
    if sys.platform == "win32":
        # Windows 的 os.kill 不能用作 POSIX 信号零探测。
        return pid == os.getpid() and start_ticks is None
    stat = read_proc_stat(pid)
    return bool(stat and stat[0] not in ("Z", "X") and
                (start_ticks is None or stat[1] == start_ticks))
