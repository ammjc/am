"""capability 降权（对应 OS 机制：Linux capabilities）。

root 的权限被拆成几十个独立 capability。容器默认只需要其中一小部分，
多余的（如 SYS_ADMIN、SYS_MODULE）应丢弃，避免容器内的 root 拿到宿主机级权力。
这里通过 ctypes 调 libcap 直接操作进程的 capability 集合。
"""
import ctypes

# use_errno=True：调用失败时可用 ctypes.get_errno() 取出错误码。
libcap = ctypes.CDLL("libcap.so.2", use_errno=True)
libc = ctypes.CDLL("libc.so.6", use_errno=True)

# capability 常量（摘自 linux/capability.h）
CAP_CHOWN = 0            # 改变文件属主
CAP_DAC_OVERRIDE = 1     # 绕过文件读写权限检查
CAP_FSETID = 4           # 设置文件 setuid/setgid 位
CAP_SETGID = 6           # 切换组 ID
CAP_SETUID = 7           # 切换用户 ID
CAP_NET_BIND_SERVICE = 10  # 绑定 1024 以下特权端口
CAP_SETFCAP = 31         # 给文件设置 capability
CAP_SYS_CHROOT = 18      # 执行 chroot
CAP_KILL = 5             # 给进程发信号

PR_SET_NO_NEW_PRIVS = 38  # prctl 选项：禁止 exec 后获得新特权


def drop() -> None:
    """execve 前禁止提权，并把 capability 收敛到白名单。

    两步：
        1) prctl(PR_SET_NO_NEW_PRIVS, 1)：即使可执行文件带 setuid 位也不提权；
        2) 清空全部 capability，再只保留上面 9 个容器运行必需的。
    """
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError("no_new_privs failed")

    # 声明 libcap 各函数的参数/返回类型，否则 ctypes 会按 int 处理导致指针被截断。
    libcap.cap_get_proc.restype = ctypes.c_void_p
    libcap.cap_get_proc.argtypes = []
    libcap.cap_clear.argtypes = [ctypes.c_void_p]
    libcap.cap_set_flag.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    libcap.cap_set_proc.argtypes = [ctypes.c_void_p]
    libcap.cap_free.argtypes = [ctypes.c_void_p]

    caps = libcap.cap_get_proc()   # 取出当前进程的 capability 集合
    if not caps:
        raise OSError("cap_get_proc failed")
    if libcap.cap_clear(caps) != 0:
        libcap.cap_free(caps)
        raise OSError("cap_clear failed")

    # 白名单：容器里最常用的 9 个 capability。
    keep = (ctypes.c_int * 9)(CAP_CHOWN, CAP_DAC_OVERRIDE, CAP_FSETID,
                              CAP_SETGID, CAP_SETUID, CAP_NET_BIND_SERVICE,
                              CAP_SETFCAP, CAP_SYS_CHROOT, CAP_KILL)
    # CAP_EFFECTIVE=0, CAP_PERMITTED=1，保持 INHERITABLE 为空。
    for field_id in (0, 1):
        if libcap.cap_set_flag(caps, field_id, 9, keep, 1) != 0:
            libcap.cap_free(caps)
            raise OSError("cap_set_flag failed")
    if libcap.cap_set_proc(caps) != 0:  # 把新集合写回进程
        libcap.cap_free(caps)
        raise OSError("cap_set_proc failed")
    libcap.cap_free(caps)
