"""MiniBox 命令行解析与参数校验。

这一层只负责"把命令行字符串变成规范化的参数对象"，
不碰任何系统资源，因此在 Windows / 普通用户下也能单独测试。
"""
import argparse
import re
from dataclasses import dataclass, field

# 内存单位换算表：b/k/m/g 分别对应 1、1024、1024^2、1024^3 字节。
_UNIT = {"": 1, "b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def parse_size(text: str | int) -> int:
    """把内存字符串解析成字节数，支持 256m / 1g / 纯数字三种写法。

    用正则拆成"数字 + 单位"两部分，再乘换算系数返回整数。
    """
    if isinstance(text, int):
        return text
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([bkmg]?)", str(text).strip().lower())
    if not m:
        raise ValueError(f"invalid size: {text}")
    return int(float(m.group(1)) * _UNIT[m.group(2)])


@dataclass
class BoxConfig:
    """容器配置对象（旧接口保留）：供测试脚本与文档示例直接使用。

    默认值含义：
        cpu_quota=50000 配周期 100000 -> 0.5 核
        mem_limit=256MB、pids_max=64
    """
    name: str = ""
    rootfs: str = ""
    cpu_quota: int = 50000
    mem_limit: int = 268435456
    pids_max: int = 64
    enable_net: bool = False
    command: list = field(default_factory=list)

    def validate(self) -> None:
        """校验配置合法性，任一不满足抛 ValueError。"""
        if not self.name or not all(c.isalnum() or c == "-" for c in self.name):
            raise ValueError("容器名只能包含字母、数字与连字符")
        if not self.rootfs:
            raise ValueError("缺少 --rootfs")
        if self.cpu_quota <= 0 or self.mem_limit <= 0 or self.pids_max <= 0:
            raise ValueError("资源配额必须为正整数")
        if not self.command:
            raise ValueError("缺少容器内待执行命令")


def _add_run_command(sub: object) -> None:
    """注册 run 子命令——参数最多的命令（含新旧两套配额写法的兼容参数）。"""
    run = sub.add_parser("run", help="创建并运行容器")
    run.add_argument("--name", default="")
    run.add_argument("--rootfs", default="", help="直接使用本地 rootfs（兼容旧用法）")
    run.add_argument("-d", "--detach", action="store_true")
    run.add_argument("-i", "--interactive", action="store_true")
    run.add_argument("-t", "--tty", action="store_true")
    run.add_argument("-it", dest="it", action="store_true")
    run.add_argument("--rm", action="store_true", help="退出后自动删除容器")
    run.add_argument("-e", "--env", action="append", default=[], metavar="KEY=VAL")
    run.add_argument("--env-file", default="")
    run.add_argument("-w", "--workdir", default=None)
    run.add_argument("-v", "--volume", action="append", default=[], metavar="SRC:DST")
    run.add_argument("-p", "--publish", action="append", default=[], metavar="HOST:PORT")
    run.add_argument("--network", default="bridge")
    run.add_argument("--restart", default="no", choices=["no", "always", "unless-stopped", "on-failure"])
    run.add_argument("--hostname", default="")
    run.add_argument("--entrypoint", default="")
    run.add_argument("--cpus", type=float, default=0.5)
    run.add_argument("-m", "--memory", default="256m")
    run.add_argument("--pids-limit", type=int, default=64)
    run.add_argument("--cpu", type=int, default=None, help=argparse.SUPPRESS)
    run.add_argument("--mem", type=int, default=None, help=argparse.SUPPRESS)
    run.add_argument("--pids", type=int, default=None, help=argparse.SUPPRESS)
    run.add_argument("--net", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("image", nargs="?")
    run.add_argument("command", nargs=argparse.REMAINDER)


def _add_lifecycle_commands(sub: object) -> None:
    """注册容器生命周期命令：ps / start / stop / restart / kill / rm。"""
    ps = sub.add_parser("ps", help="列出容器")
    ps.add_argument("-a", "--all", action="store_true")
    ps.add_argument("-q", "--quiet", action="store_true")
    sub.add_parser("list", help="列出容器（兼容旧用法）")

    for name in ("start", "restart"):
        s = sub.add_parser(name, help=f"{name} 容器")
        s.add_argument("name")

    st = sub.add_parser("stop", help="停止容器")
    st.add_argument("name")
    st.add_argument("-t", "--time", type=int, default=5)

    k = sub.add_parser("kill", help="向容器发送信号")
    k.add_argument("name")
    k.add_argument("-s", "--signal", default="TERM")

    rm = sub.add_parser("rm", help="删除容器")
    rm.add_argument("-f", "--force", action="store_true")
    rm.add_argument("names", nargs="+")


def _add_observe_commands(sub: object) -> None:
    """注册观测类命令：logs / exec / inspect / top / port / wait / stats / cp。"""
    lg = sub.add_parser("logs", help="查看容器日志")
    lg.add_argument("name")
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("--tail", type=int, default=0)

    ex = sub.add_parser("exec", help="在运行中的容器执行命令")
    ex.add_argument("-i", "--interactive", action="store_true")
    ex.add_argument("-t", "--tty", action="store_true")
    ex.add_argument("-it", dest="it", action="store_true")
    ex.add_argument("name")
    ex.add_argument("command", nargs=argparse.REMAINDER)

    for name in ("inspect", "top", "port", "wait"):
        s = sub.add_parser(name, help=f"{name} 容器")
        s.add_argument("name")

    stats = sub.add_parser("stats", help="实时资源统计")
    stats.add_argument("name", nargs="?")
    stats.add_argument("--no-stream", action="store_true")

    cp = sub.add_parser("cp", help="容器与主机间复制文件")
    cp.add_argument("src")
    cp.add_argument("dst")


def _add_image_commands(sub: object) -> None:
    """注册镜像类命令：commit / images / rmi / build。"""
    cm = sub.add_parser("commit", help="把容器提交为镜像")
    cm.add_argument("name")
    cm.add_argument("tag")

    im = sub.add_parser("images", help="列出镜像")
    im.add_argument("-q", "--quiet", action="store_true")

    ri = sub.add_parser("rmi", help="删除镜像")
    ri.add_argument("tags", nargs="+")

    bd = sub.add_parser("build", help="从 MiniBoxfile 构建镜像")
    bd.add_argument("-t", "--tag", required=True)
    bd.add_argument("context", nargs="?", default=".")


def _add_resource_commands(sub: object) -> None:
    """注册资源类命令：network / volume（各含 ls/create/inspect/rm 子动作）。"""
    net = sub.add_parser("network", help="管理网络")
    ns = net.add_subparsers(dest="action")
    ns.add_parser("ls")
    nc = ns.add_parser("create"); nc.add_argument("name")
    ni = ns.add_parser("inspect"); ni.add_argument("name")
    nr = ns.add_parser("rm"); nr.add_argument("names", nargs="+")

    vol = sub.add_parser("volume", help="管理数据卷")
    vs = vol.add_subparsers(dest="action")
    vs.add_parser("ls")
    vc = vs.add_parser("create"); vc.add_argument("name", nargs="?", default="")
    vi = vs.add_parser("inspect"); vi.add_argument("name")
    vr = vs.add_parser("rm"); vr.add_argument("names", nargs="+")


def _add_misc_commands(sub: object) -> None:
    """注册其他命令：events / version / info / rename / clean / monitor。"""
    sub.add_parser("events", help="查看事件流")
    sub.add_parser("version", help="版本信息")
    sub.add_parser("info", help="系统与运行时信息")

    ren = sub.add_parser("rename", help="重命名容器")
    ren.add_argument("old"); ren.add_argument("new")

    cl = sub.add_parser("clean", help="清理容器资源（兼容旧用法）")
    cl.add_argument("--name", required=True)

    mon = sub.add_parser("monitor", help="采样一次监控指标（兼容旧用法）")
    mon.add_argument("--name", default="default")


def build_parser() -> argparse.ArgumentParser:
    """定义全部子命令及其参数，返回 argparse 解析器。

    按职责把命令注册拆分到 6 个 _add_* 辅助函数，本函数只负责组装，
    便于单独维护某一组命令而不影响其他组。命令分组：
        运行 run；生命周期 ps/start/stop/restart/kill/rm；
        观测 logs/exec/inspect/top/wait/stats/port/cp；
        镜像 commit/images/rmi/build；资源 network/volume；
        其他 events/version/info/rename/clean/monitor。
    """
    p = argparse.ArgumentParser(
        prog="minibox",
        description="MiniBox - 基于 namespace 与 cgroup v2 的轻量级容器运行时",
    )
    sub = p.add_subparsers(dest="cmd")

    _add_run_command(sub)
    _add_lifecycle_commands(sub)
    _add_observe_commands(sub)
    _add_image_commands(sub)
    _add_resource_commands(sub)
    _add_misc_commands(sub)
    return p


def parse_args(argv: list[str] | None = None) -> tuple[str, argparse.Namespace]:
    """解析命令行，返回 (子命令名, 参数对象)；校验失败抛 ValueError。

    对 run 命令做额外处理：
        1) 统一 --cpus/-m/--pids-limit 与旧版 --cpu/--mem/--pids 的换算；
        2) 兼容旧写法 "--rootfs ./rootfs -- /bin/sh"（此时 /bin/sh 会落进 image 位）。
    """
    parser = build_parser()
    ns = parser.parse_args(argv)
    if ns.cmd is None:
        parser.print_help()
        raise SystemExit(2)
    if ns.cmd == "run":
        if ns.network not in ("none", "bridge"):
            raise ValueError("当前只实现 none 和 bridge 两种容器网络")
        try:
            ns.mem_limit = parse_size(ns.mem if ns.mem is not None else ns.memory)
            ns.cpu_quota = ns.cpu if ns.cpu is not None else int(ns.cpus * 100000)
            ns.pids_max = ns.pids if ns.pids is not None else ns.pids_limit
        except (ValueError, OverflowError) as e:
            raise ValueError(str(e)) from e
        if ns.cpu_quota <= 0 or ns.mem_limit <= 0 or ns.pids_max <= 0:
            raise ValueError("资源配额必须为正整数")
        if not ns.image and not ns.rootfs:
            raise ValueError("缺少镜像名或 --rootfs")
        if ns.command and ns.command[0] == "--":
            ns.command = ns.command[1:]
        # 兼容旧用法：--rootfs ./rootfs -- /bin/sh -c ...（此时 /bin/sh 落在 image 位置）
        if ns.rootfs and ns.image:
            ns.command = [ns.image] + ns.command
            ns.image = ""
        if ns.name and not all(c.isalnum() or c == "-" for c in ns.name):
            raise ValueError("容器名只能包含字母、数字与连字符")
        if ns.cpu_quota < 1000:
            raise ValueError("CPU 配额至少 0.01 核")
        if ns.publish and ns.network != "bridge":
            raise ValueError("端口映射要求 bridge 网络")
        seen = set()
        for item in ns.publish:
            if not re.fullmatch(r"[0-9]{1,5}:[0-9]{1,5}", item):
                raise ValueError("端口格式应为 HOST:PORT")
            host, guest = map(int, item.split(":"))
            if not (1 <= host <= 65535 and 1 <= guest <= 65535) or host in seen:
                raise ValueError("端口越界或宿主端口重复")
            seen.add(host)
    return ns.cmd, ns
