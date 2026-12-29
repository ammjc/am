"""监控采样（对应 OS 机制：/proc 与 cgroup 文件接口）。

数据来源：
    cgroup 的 cpu.stat        -> throttled_usec（被 CPU 限额节流的时间）
    cgroup 的 memory.events   -> oom_kill（因内存超限被杀的次数）
    cgroup 的 memory.current  -> 当前内存用量
采样结果写入 evidence/monitor.csv，超阈值时打印 WARN 告警。
systemd 服务每 10 秒调用一次 sample()。
"""
import csv
import os
from datetime import datetime
from .cgroup import _box_dir

CSV_PATH = "evidence/monitor.csv"


def _read_int(path: str) -> int:
    """读一个只含单个整数的 cgroup 文件（如 memory.current）；失败返回 0。"""
    try:
        with open(path) as f:
            return int(f.readline().strip())
    except (OSError, ValueError):
        return 0


def _stat_value(path: str, key: str) -> int:
    """读 key-value 格式的 cgroup 文件（如 cpu.stat），返回指定 key 的值。

    cpu.stat 内容形如：
        period_usec 1000000
        throttled_usec 500000
    """
    try:
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0] == key:
                    return int(parts[1])
    except OSError:
        pass
    return 0


def collect(name: str) -> dict[str, int]:
    """采集一次指标，返回字典，供 stats 实时统计与 sample 落盘共用。"""
    box = _box_dir(name)
    return {
        "throttled": _stat_value(os.path.join(box, "cpu.stat"), "throttled_usec"),
        "oom": _stat_value(os.path.join(box, "memory.events"), "oom_kill"),
        "mem": _read_int(os.path.join(box, "memory.current")),
    }


def sample(name: str) -> bool:
    """采样一次并追加写入 CSV；资源压力超阈值时打印告警。"""
    data = collect(name)
    os.makedirs("evidence", exist_ok=True)
    with open(CSV_PATH, "a", newline="") as f:
        w = csv.writer(f)
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    name, data["throttled"], data["oom"], data["mem"]])
    # 告警阈值：发生 OOM，或 CPU 被节流超过 1 秒。
    if data["oom"] > 0 or data["throttled"] > 1000000:
        print(f"WARN: {name} resource pressure "
              f"(oom={data['oom']}, throttled={data['throttled']}us)")
    return True
