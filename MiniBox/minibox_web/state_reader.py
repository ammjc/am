"""状态读取层：为网页面板提供容器列表、镜像、事件与资源指标。

设计原则：只读，不执行任何 minibox 命令。
- 容器/镜像元数据：读 MiniBox 的 JSON 状态文件（沿用 state.home() 的目录约定）
- 资源指标：直接读 cgroup v2 的 cpu.stat / memory.current 等文件
这样做的好处是面板刷新快、无副作用，也不会和终端里正在运行的命令冲突。

目录优先级与 MiniBox 一致：MINIBOX_HOME > /var/lib/minibox > ~/.local/share/minibox
"""
import os
import json
import glob

CGROUP_ROOT = "/sys/fs/cgroup/minibox"


def _home() -> str:
    """返回 MiniBox 状态目录，逻辑与 state.py 的 home() 保持一致。"""
    h = os.environ.get("MINIBOX_HOME")
    if h:
        return os.path.abspath(h)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return "/var/lib/minibox"
    return os.path.expanduser("~/.local/share/minibox")


def _read_json(path: str) -> dict | None:
    """安全读取 JSON 文件，失败返回 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


from minibox.util import is_pid_alive


def _cgroup_metrics(name: str) -> dict[str, int]:
    """读取单个容器的 cgroup 指标，失败时字段留空。"""
    base = os.path.join(CGROUP_ROOT, name)
    metrics = {"cpu_ns": 0, "mem_bytes": 0, "mem_max": 0, "pids": 0}

    def read_num(path):
        try:
            with open(path) as f:
                text = f.read().strip()
                if text == "max":
                    return 0
                return int(text.split()[0])
        except (OSError, ValueError, IndexError):
            return 0

    # cpu.stat 里 usage_usec 是累计 CPU 使用时间（微秒）
    cpu_stat = os.path.join(base, "cpu.stat")
    try:
        with open(cpu_stat) as f:
            for line in f:
                if line.startswith("usage_usec"):
                    metrics["cpu_ns"] = int(line.split()[1]) * 1000
                    break
    except (OSError, ValueError, IndexError):
        pass

    metrics["mem_bytes"] = read_num(os.path.join(base, "memory.current"))
    metrics["mem_max"] = read_num(os.path.join(base, "memory.max"))

    try:
        with open(os.path.join(base, "pids.current")) as f:
            metrics["pids"] = int(f.read().strip())
    except (OSError, ValueError):
        pass

    return metrics


def list_containers() -> list[dict]:
    """返回全部容器记录，附带实时 running 状态与 cgroup 指标。"""
    records = []
    pattern = os.path.join(_home(), "containers", "*.json")
    for path in sorted(glob.glob(pattern)):
        rec = _read_json(path)
        if not rec:
            continue
        pid = rec.get("pid")
        running = is_pid_alive(pid, rec.get("start_ticks"))
        # 状态优先按 PID 存活判断，避免进程崩溃后元数据仍停留在 running
        rec["running"] = running
        rec["metrics"] = _cgroup_metrics(rec.get("name", ""))
        records.append({k: rec.get(k) for k in ("id", "name", "image", "running", "metrics")})
    return records


def list_images() -> list[dict]:
    """返回镜像列表（每个镜像目录的 config.json）。"""
    result = []
    pattern = os.path.join(_home(), "images", "*", "config.json")
    for path in sorted(glob.glob(pattern)):
        meta = _read_json(path)
        if meta:
            result.append({k: meta.get(k) for k in ("tag", "id", "size", "created")})
    return result


def list_events(limit: int = 30) -> list[str]:
    """返回最近 N 条事件行。"""
    path = os.path.join(_home(), "events.log")
    try:
        with open(path, encoding="utf-8") as f:
            from collections import deque
            return list(deque((" ".join(line.split()[:4]) for line in f if line.strip()), maxlen=limit))
    except OSError:
        return []


def host_info() -> dict:
    """返回宿主机基本信息，供「系统信息」卡片展示。"""
    info = {
        "home": _home(),
        "cgroup_available": os.path.isfile("/sys/fs/cgroup/cgroup.controllers"),
        "is_root": hasattr(os, "geteuid") and os.geteuid() == 0,
    }
    try:
        with open("/proc/version") as f:
            info["kernel"] = f.read().strip()
    except OSError:
        info["kernel"] = "未知"
    return info
