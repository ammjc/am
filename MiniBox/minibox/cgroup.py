"""cgroup v2 资源限额（对应 OS 机制：控制组）。

cgroup v2 是单层级树，一切通过读写 /sys/fs/cgroup 下的文件实现：
    cpu.max         CPU 限额（格式："配额 周期"，如 "50000 100000" 表示 50%）
    memory.max      内存上限（字节，或 "max"）
    pids.max        最大进程数
    cgroup.procs    加入该 cgroup 的进程 PID 列表
用"写文件"代替"调 API"，正是 cgroup 相比其他机制最容易观测和验证的地方。
"""
import os
from .config import BoxConfig

CGROUP_ROOT = "/sys/fs/cgroup"   # cgroup v2 统一挂载点
SUBSYS = "minibox"               # 我们在根下创建的自定义层级名


def _write(path: str, value: str | int) -> bool:
    """向 cgroup 控制文件写值；失败返回 False 而不抛异常（便于统一处理）。"""
    try:
        with open(path, "w") as f:
            f.write(str(value))
        return True
    except OSError:
        return False


def _base() -> str:
    """返回我们创建的 cgroup 层级根目录，如 /sys/fs/cgroup/minibox。"""
    return os.path.join(CGROUP_ROOT, SUBSYS)


def _box_dir(name: str) -> str:
    """返回某个容器专属的 cgroup 目录。"""
    return os.path.join(_base(), name)


def create(cfg: BoxConfig) -> bool:
    """创建容器的 cgroup 并写入 CPU/内存/进程数三项限额。

    注意：必须先在父目录写 subtree_control 启用 cpu/memory/pids 控制器，
    子 cgroup 里的限额文件才会出现——否则写 memory.max 会报 ENOENT
    （这是开发日志里的经典排障点）。
    """
    os.makedirs(_base(), exist_ok=True)
    if not _write(os.path.join(_base(), "cgroup.subtree_control"), "+cpu +memory +pids"):
        raise RuntimeError("父级未委派 cpu / memory / pids，检查 cgroup.controllers 和写权限")

    box = _box_dir(cfg.name)
    try:
        os.mkdir(box)
    except FileExistsError:
        raise RuntimeError(f"container {cfg.name} already exists")

    ok = True
    # CPU：50000/100000 = 每个 100ms 周期最多用 50ms，即限制 0.5 核。
    ok &= _write(os.path.join(box, "cpu.max"), f"{cfg.cpu_quota} 100000")
    ok &= _write(os.path.join(box, "memory.max"), cfg.mem_limit)
    ok &= _write(os.path.join(box, "pids.max"), cfg.pids_max)
    if not ok:
        cleanup(cfg.name)
        raise RuntimeError("write cgroup limits failed")
    return True


def add_pid(name: str, pid: int) -> bool:
    """把容器 init 进程加入 cgroup —— 加入后限额才对该进程树生效。

    写 cgroup.procs 会把进程及其之后 fork 的子进程都纳入本 cgroup。
    """
    path = os.path.join(_box_dir(name), "cgroup.procs")
    if not _write(path, pid):
        return False
    try:
        with open(path) as stream:
            return str(pid) in stream.read().split()
    except OSError:
        return False


def cleanup(name: str)-> bool:
    """删除容器的 cgroup 目录；若还有进程在里面则目录忙、删除失败。"""
    box = _box_dir(name)
    if not os.path.isdir(box):
        return True
    try:
        os.rmdir(box)
        return True
    except OSError:
        return False  # 目录忙：仍有进程


def exists(name: str)-> bool:
    """判断某个容器的 cgroup 是否存在。"""
    return os.path.isdir(_box_dir(name))


def list_containers() -> list[str]:
    """列出当前所有容器 cgroup（跳过 cgroup.* 控制文件）。"""
    base = _base()
    if not os.path.isdir(base):
        return []
    out = []
    for entry in os.listdir(base):
        if entry.startswith("cgroup.") or "." in entry:
            continue
        if os.path.isdir(os.path.join(base, entry)):
            out.append(entry)
    return out
