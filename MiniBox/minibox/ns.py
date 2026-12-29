"""namespace 初始化与 rootfs 切换（对应 OS 机制：命名空间 + 挂载 + pivot_root）。

为什么用 unshare 而不用 clone()？
    clone() 的子进程回调是运行在新栈上的 C 函数指针，Python 解释器状态
    （GIL、栈帧）无法安全地在那个上下文里运行。所以改用 unshare(1) 命令
    （调用 unshare 系统调用）先创建命名空间，再由本模块的 bootstrap()
    在新命名空间内完成 hostname、pivot_root、procfs 挂载。
"""
import ctypes
import os
import stat

# 通过 ctypes 直接调用 glibc，绕开 Python 标准库没有暴露的 syscall。
libc = ctypes.CDLL("libc.so.6", use_errno=True)
# MNT_DETACH：懒卸载，即使挂载点正被使用也能分离（卸载旧的 /proc、.oldroot 用）。
MNT_DETACH = 2


def _check(rc: int, what: str) -> None:
    """检查系统调用返回值：非 0 视为失败，读取 errno 抛出带原因的 OSError。"""
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"{what} failed: {os.strerror(err)}")


def set_hostname(name: str) -> None:
    """改主机名 —— 验证 UTS namespace 是否生效的关键证据。

    因为容器有独立的 UTS namespace，这里改主机名不会影响宿主机。
    答辩时可对比容器内外的 `hostname` 输出来证明隔离。
    """
    _check(libc.sethostname(name.encode(), len(name.encode())), "sethostname")


def mount_proc() -> None:
    """卸载继承的旧 /proc，在新根挂载独立 procfs。

    必须先 umount 旧的 /proc，否则容器里的 `ps` 仍会看到宿主机进程
    （这正是开发日志里的一个排障点）。
    """
    libc.umount2(b"/proc", MNT_DETACH)
    os.makedirs("/proc", exist_ok=True)
    _check(libc.mount(b"proc", b"/proc", b"proc", 14, None), "mount proc")


def pivot_root(rootfs: str) -> None:
    """切换到新的根文件系统 —— 容器的"文件隔离"由此实现。

    步骤：
        1) 先把 rootfs 自绑定挂载（self bind mount），使它成为可 pivot 的挂载点；
        2) 在 rootfs 内建 .oldroot 目录，用来暂存旧根；
        3) 调用 pivot_root(".", "./.oldroot") 交换新旧根；
        4) 懒卸载并删除 .oldroot，最后 chdir("/")。
    """
    MS_BIND = 0x1000   # 绑定挂载：把一个目录挂到另一个位置
    MS_REC = 0x4000    # 递归：连同子挂载一起
    _check(libc.mount(rootfs.encode(), rootfs.encode(), None,
                      MS_BIND | MS_REC, None), "self bind mount")
    os.chdir(rootfs)
    oldroot = os.path.join(rootfs, ".oldroot")
    os.makedirs(oldroot, exist_ok=True)
    # pivot_root(new_root, put_old)：把 new_root 变成根，旧根挪到 put_old。
    if hasattr(libc, "pivot_root"):
        rc = libc.pivot_root(b".", b"./.oldroot")
    else:
        number = {"x86_64": 155, "aarch64": 41, "riscv64": 41}.get(os.uname().machine)
        if number is None:
            raise OSError("unsupported pivot_root architecture")
        rc = libc.syscall(number, b".", b"./.oldroot")
    _check(rc, "pivot_root")
    os.chdir("/")
    _check(libc.umount2(b"/.oldroot", MNT_DETACH), "detach old root")
    try:
        os.rmdir("/.oldroot")
    except OSError:
        pass
    os.chdir("/")


def mount_tmpfs_dev() -> None:
    """为每个容器提供独立、最小化的设备目录。"""
    os.makedirs("/dev", exist_ok=True)
    _check(libc.mount(b"tmpfs", b"/dev", b"tmpfs", 2, b"mode=755,size=1m"), "dev")
    for name, major, minor in [("null", 1, 3), ("zero", 1, 5), ("tty", 5, 0),
                               ("random", 1, 8), ("urandom", 1, 9)]:
        path = "/dev/" + name
        os.mknod(path, stat.S_IFCHR | 0o666, os.makedev(major, minor))
        os.chmod(path, 0o666)


def mount_bind(src: str, dst: str) -> None:
    """把宿主机目录绑定挂载到容器内路径 —— 数据卷 -v 的底层实现。

    底层仍是 mount 系统调用，只是带 MS_BIND 标志，因此容器内看到的是
    宿主机同一份目录，实现数据持久化。
    """
    MS_BIND = 0x1000
    MS_REC = 0x4000
    target = dst if dst.startswith("/") else "/" + dst
    os.makedirs(target, exist_ok=True)
    _check(libc.mount(src.encode(), target.encode(), None,
                      MS_BIND | MS_REC, None), f"bind mount {src} -> {dst}")


def bootstrap(rootfs: str, name: str, volumes=()) -> None:
    """在新命名空间内按序执行：改 hostname -> 切根 -> 挂 procfs -> 挂 /dev。

    这个函数由 minibox.bootstrap 模块在新 unshare 出来的命名空间中调用。
    """
    set_hostname(name)
    for src, dst in volumes:
        target = os.path.realpath(os.path.join(rootfs, dst.lstrip("/")))
        if os.path.commonpath([rootfs, target]) != rootfs or target == rootfs:
            raise ValueError("挂载目标越界")
        mount_bind(src, target)
    pivot_root(rootfs)
    mount_proc()
    mount_tmpfs_dev()
