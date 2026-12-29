#!/usr/bin/env python3
"""MiniBox CLI 总入口：基于 Linux namespace 与 cgroup v2 的轻量级容器运行时。

职责很单一：解析子命令 -> 分发到对应模块函数 -> 把返回值作为退出码。
所有具体逻辑都在 minibox/ 包里（runtime/config/image/monitor/state）。
"""
import sys

from minibox.config import parse_args
from minibox import runtime, monitor, image, state
from minibox.util import log_err


def main(argv: list[str] | None = None) -> int:
    """命令分发器：一个 if 分支对应一个子命令。

    错误处理分两类：
        ValueError  -> 参数校验失败，退出码 2；
        RuntimeError -> 运行期错误（如容器不存在），退出码 1。
    """
    try:
        cmd, ns = parse_args(argv)
    except ValueError as e:
        log_err(str(e))
        return 2

    try:
        # ---- 容器生命周期 ----
        if cmd == "run":
            return runtime.run(ns)
        if cmd == "list":
            return runtime.legacy_list()
        if cmd == "ps":
            return runtime.ps(ns)
        if cmd == "start":
            return runtime.start(ns.name)
        if cmd == "stop":
            return runtime.stop(ns.name, ns.time)
        if cmd == "restart":
            return runtime.restart(ns.name)
        if cmd == "kill":
            return runtime.kill(ns.name, ns.signal)
        if cmd == "rm":
            return runtime.rm(ns)
        # ---- 观测与调试 ----
        if cmd == "logs":
            return runtime.logs(ns)
        if cmd == "exec":
            return runtime.exec_in(ns)
        if cmd == "inspect":
            return runtime.inspect(ns.name)
        if cmd == "top":
            return runtime.top(ns.name)
        if cmd == "wait":
            return runtime.wait(ns.name)
        if cmd == "port":
            return runtime.port(ns.name)
        if cmd == "stats":
            return runtime.stats(ns)
        if cmd == "cp":
            return runtime.cp(ns)
        if cmd == "rename":
            return runtime.rename(ns.old, ns.new)
        # ---- 镜像 ----
        if cmd == "commit":
            image.commit(ns.name, ns.tag)
            return 0
        if cmd == "images":
            return runtime.images(ns)
        if cmd == "rmi":
            for tag in ns.tags:
                image.remove(tag)
            return 0
        if cmd == "build":
            image.build(ns.tag, ns.context)
            return 0
        # ---- 网络、卷、事件、信息 ----
        if cmd == "network":
            return runtime.network(ns)
        if cmd == "volume":
            return runtime.volume(ns)
        if cmd == "events":
            return runtime.events_cmd()
        if cmd == "version":
            return runtime.version()
        if cmd == "info":
            return runtime.info()
        # ---- 兼容旧用法的命令 ----
        if cmd == "clean":
            return runtime.legacy_cleanup(ns.name)
        if cmd == "monitor":
            return 0 if monitor.sample(ns.name) else 1
    except (RuntimeError, ValueError, OSError) as e:
        log_err(str(e))
        return 1
    return 2  # 未匹配到任何命令


if __name__ == "__main__":
    sys.exit(main())
