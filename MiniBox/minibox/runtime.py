"""运行时编排：镜像 -> cgroup -> unshare -> bootstrap -> 生命周期管理。

这是 MiniBox 的"大脑"：把各底层模块（cgroup/net/state/image/monitor）串起来，
实现 run/start/stop/exec/logs 等全部容器生命周期命令。
核心链路：
    run() -> _launch() -> cgroup.create() + unshare 启动 bootstrap
          -> 记录 PID 到 cgroup -> _finish() 负责清理与重启策略。
"""
import json
import contextlib
import socket
from . import snapshot
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

from . import cgroup, net, state, image, monitor
from .util import log_info, log_err, is_pid_alive, read_proc_stat

# unshare 的命名空间标志：
#   --fork 派生子进程、--pid 进程、--mount 挂载点、--uts 主机名、--ipc、--net 网络。
# 这五个 namespace 正是 F1"隔离运行"要验证的对象。
UNSHARE_FLAGS = ["--fork", "--pid", "--mount", "--uts", "--ipc", "--net"]


def _child_pid(unshare_pid: int) -> int:
    """读取 unshare --fork 产生的容器内 init 进程 PID。

    unshare --fork 后，真正的容器进程是它的子进程。
    /proc/<pid>/task/<pid>/children 记录了子进程 PID——这也是一个 /proc 机制的应用。
    最多尝试 20 次、每次 50ms，等待子进程出现。
    """
    path = f"/proc/{unshare_pid}/task/{unshare_pid}/children"
    for _ in range(20):
        try:
            with open(path) as f:
                parts = f.read().split()
                if parts:
                    return int(parts[0])
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(0.05)
    return unshare_pid  # 读不到时退化用 unshare 自己的 PID


def _env_from(ns: object) -> dict[str, str]:
    """合并环境变量：先读 --env-file 文件，再叠加 -e KEY=VAL（后者优先）。"""
    env = {}
    if ns.env_file and os.path.exists(ns.env_file):
        with open(ns.env_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    k, sep, v = line.partition("=")
                    if sep:
                        env[k.strip()] = v.strip().strip('"')
    for item in ns.env:
        k, sep, v = item.partition("=")
        env[k] = v if sep else ""
    return env


def _ports_from(ns: object) -> dict[str, str]:
    """解析端口映射 -p：支持 HOST:GUEST 与 IP:HOST:GUEST 两种写法。"""
    ports = {}
    for item in ns.publish:
        parts = item.split(":")
        if len(parts) == 2:
            ports[parts[0]] = parts[1]
        elif len(parts) == 3:
            ports[parts[1]] = parts[2]
    return ports


def _volumes_from(ns: object) -> list[list[str]]:
    """解析数据卷 -v SRC:DST；相对路径的 SRC 指向状态目录下的 volumes/。"""
    vols = []
    for item in ns.volume:
        src, sep, dst = item.partition(":")
        if not sep:
            raise ValueError(f"bad volume: {item}")
        if not os.path.isabs(src):
            src = state._d("volumes", src)
            os.makedirs(src, exist_ok=True)
        vols.append([src, dst])
    return vols


def _is_running(rec: dict) -> bool:
    """判断容器是否真的在运行（排除僵尸进程与 PID 复用误判）。

    通过 util.is_pid_alive 统一实现，并带上创建时记录的 start_ticks 防止 PID 复用。
    旧版记录没有 start_ticks 字段时，退化为只排除僵尸进程。
    """
    return is_pid_alive(rec.get("pid"), rec.get("start_ticks"))


def _limits(rec: dict) -> SimpleNamespace:
    """把容器记录里的配额字段转成 cgroup.create() 需要的配置对象。"""
    return SimpleNamespace(
        name=rec["name"],
        cpu_quota=rec.get("cpu_quota", 50000),
        mem_limit=rec.get("mem_limit", 268435456),
        pids_max=rec.get("pids_max", 64),
    )


def _expect(gate, proc, expected):
    deadline = time.monotonic() + 12
    gate.settimeout(0.08)
    while time.monotonic() < deadline:
        try:
            if gate.recv(1) == expected:
                return
            break
        except socket.timeout:
            if proc.poll() is not None:
                break
    raise RuntimeError("bootstrap 未通过启动检查，请查看容器日志")


def _spawn(rec, log):
    """协议 I → G → R。init 先报到，父进程放行后才可执行负载。"""
    with contextlib.ExitStack() as stack:
        gate, child = socket.socketpair()
        stack.enter_context(gate)
        stack.enter_context(child)
        cfg = dict(rootfs=rec["rootfs"], name=rec["name"], gate=child.fileno(),
                   command=rec.get("command") or ["/bin/sh"], env=rec.get("env", {}),
                   workdir=rec.get("workdir") or "/", hostname=rec.get("hostname") or rec["name"],
                   volumes=rec.get("volumes", []))
        cmd = ["unshare", *UNSHARE_FLAGS, "--kill-child=KILL", sys.executable, "-m", "minibox.bootstrap"]
        proc = subprocess.Popen(cmd, env=dict(os.environ, MINIBOX_CONFIG=json.dumps(cfg)),
                                stdout=None if rec.get("interactive") else log, stderr=subprocess.STDOUT, start_new_session=True,
                                pass_fds=(child.fileno(),))
        child.close()
        try:
            _expect(gate, proc, b"I")
            pid = _child_pid(proc.pid)
            stat, init = read_proc_stat(proc.pid), read_proc_stat(pid)
            if not stat or not init or pid == proc.pid or not cgroup.add_pid(rec["name"], pid):
                raise RuntimeError("未确认 init 进程或 cgroup 归属，拒绝启动")
            rec.update(pid=proc.pid, init_pid=pid, start_ticks=stat[1], init_ticks=init[1])
            if rec.get("network", "bridge") == "bridge":
                rec["bridge_ip"] = net.lease(rec["name"])
                if not net.init(rec["name"], pid, rec["bridge_ip"]):
                    net.cleanup(rec)
                    if rec.get("ports"):
                        raise RuntimeError("网桥不可用，无法发布端口")
                    log_err("网桥不可用，继续使用隔离网络")
                elif rec.get("ports"):
                    net.publish(rec["bridge_ip"], rec["ports"])
            gate.sendall(b"G")
            _expect(gate, proc, b"R")
            return proc
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            raise


def _launch(rec: dict, detach: bool = False) -> int:
    name = rec["name"]
    if not os.path.isdir(rec["rootfs"]):
        raise RuntimeError("rootfs not found")
    if not sys.platform.startswith("linux"):
        raise RuntimeError("容器需要 Linux，请使用 Ubuntu 或 WSL2")
    if not rec.get("private_root"):
        snapshot.prepare(rec, rec["rootfs"])
        state.save_container(rec)
    cgroup.create(_limits(rec))
    proc = None
    try:
        with open(state.log_path(name), "ab") as log:
            rec["log_offset"] = log.tell()
            proc = _spawn(rec, log)
        rec.update(status="running", exit_code=None)
        state.save_container(rec)
        state.event("start", name, "detach" if detach else "foreground")
        log_info(f"container {name} started, init={rec['init_pid']}")
        if detach:
            try:
                rc = proc.wait(timeout=0.06)
            except subprocess.TimeoutExpired:
                return 0
        else:
            rc = proc.wait()
    except BaseException:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        net.cleanup(rec)
        cgroup.cleanup(name)
        rec.update(status="failed", pid=None, init_pid=None, exit_code=125)
        state.save_container(rec)
        state.event("failed", name)
        raise
    _finish(rec, rc)
    if not detach and not rec.get("interactive"):
        with open(state.log_path(name), "rb") as f:
            f.seek(rec.get("log_offset", 0))
            shutil.copyfileobj(f, sys.stdout.buffer)
    if rec.get("auto_remove"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(state.log_path(name))
    return rc


def _finish(rec: dict, rc: int) -> None:
    """运行结束后的清理、状态更新，以及按重启策略决定是否拉起。"""
    cgroup.cleanup(rec["name"])
    net.cleanup(rec)
    rec.update(status="exited", exit_code=rc, pid=None, init_pid=None)
    state.save_container(rec)
    state.event("die", rec["name"], f"code={rc}")
    log_info(f"container {rec['name']} exited, code={rc}")
    # --rm：退出即删除容器记录。
    if rec.get("auto_remove"):
        snapshot.discard(rec)
        state.delete_container(rec["name"])
        log_info(f"auto-removed {rec['name']}")
        return
    # --restart：always/unless-stopped 总重启，on-failure 仅异常退出时重启。
    policy = rec.get("restart", "no")
    if rec.get("retries", 0) < 3 and (policy in ("always", "unless-stopped") or (policy == "on-failure" and rc != 0)):
        rec["retries"] = rec.get("retries", 0) + 1
        state.event("restart", rec["name"], policy)
        _launch(rec, detach=True)


def run(ns: object) -> int:
    """run 命令：创建容器记录并启动。

    先查重名、校验 --rootfs、解析镜像，再组装完整的容器配置字典，
    保存后调用 _launch 真正启动。
    """
    name = ns.name or state.new_id()
    if not sys.platform.startswith("linux"):
        raise RuntimeError("容器需要 Linux，请使用 Ubuntu 或 WSL2")
    if state.load_container(name):
        log_err(f"container already exists: {name}")
        return 1
    if ns.rootfs and not os.path.isdir(ns.rootfs):
        log_err(f"rootfs not found: {ns.rootfs}")
        return 1
    try:
        meta = image.resolve(ns.rootfs or ns.image)
    except (RuntimeError, OSError) as e:
        log_err(str(e))
        return 1

    command = list(ns.command) or list(meta.get("command") or ["/bin/sh"])
    if ns.entrypoint:
        command = shlex.split(ns.entrypoint) + command
    try:
        volumes = _volumes_from(ns)
    except ValueError as e:
        log_err(str(e))
        return 1
    rec = {
        "id": state.new_id(),
        "name": name,
        "image": ns.image or ns.rootfs or meta.get("tag", ""),
        "rootfs": meta["rootfs"],
        "command": command,
        "env": {**meta.get("env", {}), **_env_from(ns)},
        "workdir": ns.workdir or meta.get("workdir") or "/",
        "interactive": bool(not ns.detach and (ns.it or ns.interactive or ns.tty)),
        "hostname": ns.hostname,
        "volumes": volumes,
        "ports": _ports_from(ns),
        "network": ns.network,
        "restart": ns.restart,
        "cpu_quota": ns.cpu_quota,
        "mem_limit": ns.mem_limit,
        "pids_max": ns.pids_max,
        "auto_remove": ns.rm,
        "created": state.now(),
        "status": "created",
        "pid": None,
        "init_pid": None,
        "exit_code": None,
    }
    state.reserve_container(rec)
    try:
        snapshot.prepare(rec, meta["rootfs"])
        state.save_container(rec)
        state.event("create", name, rec["image"])
        return _launch(rec, detach=ns.detach)
    except BaseException:
        if not rec.get("private_root") or rec.get("auto_remove"):
            snapshot.discard(rec)
            state.delete_container(name)
        else:
            rec.update(status="failed", pid=None, init_pid=None)
            state.save_container(rec)
        raise


def ps(ns: object) -> int:
    """ps 命令：按表格式列出容器；-a 显示所有，默认只显示运行中的，-q 只输出 ID。"""
    recs = state.list_containers()
    if not ns.all:
        recs = [r for r in recs if _is_running(r)]
    if ns.quiet:
        for r in recs:
            print(r["id"])
        return 0
    print(f"{'CONTAINER ID':<14}{'NAME':<20}{'IMAGE':<22}{'STATUS':<12}{'PORTS':<20}COMMAND")
    for r in recs:
        status = "running" if _is_running(r) else "exited"
        ports = ",".join(f"{h}->{c}" for h, c in r.get("ports", {}).items())
        print(f"{r['id']:<14}{r['name']:<20}{r['image'][:21]:<22}{status:<12}{ports[:19]:<20}"
              f"{' '.join(r.get('command', []))[:40]}")
    return 0


def _get(name: str) -> dict:
    """按名字取容器记录，不存在则抛异常（由入口统一转成错误信息）。"""
    rec = state.load_container(name)
    if not rec:
        raise RuntimeError(f"no such container: {name}")
    return rec


def start(name: str) -> int:
    """start 命令：把已停止的容器重新以后台模式启动。"""
    rec = _get(name)
    if _is_running(rec):
        log_err(f"container already running: {name}")
        return 1
    if rec.get("status") == "running":
        net.cleanup(rec)
        cgroup.cleanup(name)
    rec.update(interactive=False, retries=0)
    return _launch(rec, detach=True)


def stop(name: str, timeout: int = 5) -> int:
    """stop 命令：先发 SIGTERM 优雅停止，超时后 SIGKILL 强杀，最后清理资源。"""
    rec = _get(name)
    pid = rec.get("pid")
    if not pid or not _is_running(rec):
        log_err(f"container not running: {name}")
        return 1
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)  # 杀整个进程组
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline and _is_running(rec):
        time.sleep(0.1)
    if _is_running(rec):
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            pass
    deadline = time.monotonic() + 2
    while _is_running(rec) and time.monotonic() < deadline:
        time.sleep(0.03)
    if _is_running(rec):
        raise RuntimeError("进程未退出，保留状态")
    cgroup.cleanup(name)
    net.cleanup(rec)
    rec.update(status="stopped", pid=None, init_pid=None, exit_code=None,
               restart="no")  # 手动 stop 时关闭自动重启
    state.save_container(rec)
    state.event("stop", name)
    log_info(f"container {name} stopped")
    return 0


def restart(name: str) -> int:
    """restart 命令：运行中先 stop，再 start。"""
    rec = _get(name)
    if _is_running(rec):
        stop(name)
    return start(name)


def kill(name: str, sig: str = "TERM") -> int:
    """kill 命令：向容器 init 进程发送指定信号（-s 参数）。"""
    rec = _get(name)
    if not _is_running(rec):
        log_err(f"container not running: {name}")
        return 1
    if not is_pid_alive(rec.get("init_pid"), rec.get("init_ticks")):
        raise RuntimeError("init 进程已退出")
    number = getattr(signal, f"SIG{sig.upper()}", None)
    if number not in signal.valid_signals():
        raise ValueError("未知信号")
    try:
        os.kill(rec["init_pid"] or rec["pid"], number)
    except OSError as e:
        log_err(str(e))
        return 1
    state.event("kill", name, str(sig))
    return 0


def rm(ns: object) -> int:
    """rm 命令：删除容器元数据与日志；运行中的容器需 -f 强制（先 stop）。"""
    rc = 0
    for name in ns.names:
        rec = state.load_container(name)
        if not rec:
            log_err(f"no such container: {name}")
            rc = 1
            continue
        if _is_running(rec):
            if not ns.force:
                log_err(f"cannot remove running container {name} (use -f)")
                rc = 1
                continue
            stop(name)
        net.cleanup(rec)
        cgroup.cleanup(name)
        snapshot.discard(rec)
        state.delete_container(name)
        try:
            os.unlink(state.log_path(name))
        except OSError:
            pass
        state.event("destroy", name)
        log_info(f"removed {name}")
    return rc


def logs(ns: object) -> int:
    """logs 命令：查看容器日志；-f 跟随（tail -f），--tail 只看末尾 N 行。"""
    _get(ns.name)
    path = state.log_path(ns.name)
    if not os.path.exists(path):
        return 0
    if ns.follow:
        return subprocess.call(["tail", "-f", path])
    from collections import deque
    with open(path, errors="replace") as stream:
        lines = deque(stream, maxlen=ns.tail) if ns.tail > 0 else stream
        for line in lines:
            sys.stdout.write(line)
    return 0


def exec_in(ns: object) -> int:
    """exec 命令：用 nsenter 进入运行中容器的各 namespace 执行命令。

    nsenter -t <pid> --mount --uts --ipc --net --pid 进入目标进程所在命名空间，
    这也是 namespace 隔离的可验证体现。
    """
    rec = _get(ns.name)
    if not _is_running(rec):
        log_err(f"container not running: {ns.name}")
        return 1
    if not is_pid_alive(rec.get("init_pid"), rec.get("init_ticks")):
        raise RuntimeError("init 进程已退出")
    cmd = list(ns.command) or ["/bin/sh"]
    argv = ["nsenter", "-t", str(rec["init_pid"] or rec["pid"]),
            "--mount", "--uts", "--ipc", "--net", "--pid", "--root", "--wd=/", "--"] + cmd
    state.event("exec", ns.name, " ".join(cmd))
    return subprocess.call(argv, env={"PATH": "/bin:/usr/bin:/usr/sbin:/sbin"})


def inspect(name: str) -> int:
    """inspect 命令：以 JSON 输出容器全部元数据，并补上实时 State 字段。"""
    rec = _get(name)
    rec["State"] = "running" if _is_running(rec) else ("exited" if rec.get("status") == "running" else rec.get("status", "exited"))
    print(json.dumps(rec, ensure_ascii=False, indent=2))
    return 0


def top(name: str) -> int:
    """top 命令：进入容器的 PID namespace 看进程列表——验证 PID 隔离。"""
    rec = _get(name)
    if not _is_running(rec):
        return 1
    return exec_in(SimpleNamespace(name=name, command=["/bin/ps"]))


def wait(name: str) -> int:
    """wait 命令：阻塞等待容器退出，返回其退出码。"""
    rec = _get(name)
    while _is_running(rec):
        time.sleep(0.2)
        rec = state.load_container(name) or rec
    code = rec.get("exit_code")
    print(code if code is not None else "unknown")
    return 0


def port(name: str) -> int:
    """port 命令：列出容器的端口映射。"""
    rec = _get(name)
    for host, guest in rec.get("ports", {}).items():
        print(f"0.0.0.0:{host}->{guest}/tcp")
    return 0


def cp(args: object) -> int:
    """cp 命令：在容器 rootfs 与宿主机之间复制文件（不支持容器到容器）。

    "容器名:路径"形式的参数会被解析成 (容器名, 路径)。
    """
    def parse(s):
        if ":" in s and not os.path.exists(s):
            n, p = s.split(":", 1)
            return n, p
        return None, s

    src_name, src_path = parse(args.src)
    dst_name, dst_path = parse(args.dst)
    if src_name and dst_name:
        log_err("cannot copy between two containers")
        return 1
    if src_name:
        rec = _get(src_name)
        src = snapshot.inside(rec["rootfs"], src_path)
        dst = dst_path
    else:
        dst_rec = _get(dst_name) if dst_name else None
        dst = snapshot.inside(dst_rec["rootfs"], dst_path) if dst_rec else dst_path
        src = args.src
    if not os.path.exists(src):
        log_err(f"source not found: {src}")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)
    return 0


def rename(old: str, new: str) -> int:
    """rename 命令：改容器名（检查新名未被占用）。"""
    rec = _get(old)
    if state.load_container(new):
        log_err(f"name already used: {new}")
        return 1
    if _is_running(rec):
        raise RuntimeError("请先停止再重命名")
    if rec.get("status") == "running":
        net.cleanup(rec)
        cgroup.cleanup(old)
    rec["name"] = new
    if os.path.isfile(state.log_path(old)):
        os.replace(state.log_path(old), state.log_path(new))
    state.save_container(rec)
    state.delete_container(old)
    state.event("rename", old, new)
    return 0


def stats(ns: object) -> int:
    """stats 命令：实时显示资源统计；默认连续 5 次每秒一次，--no-stream 只采一次。

    数据来自 monitor.collect()，即 cgroup 的 cpu.stat/memory.events。
    """
    recs = [state.load_container(ns.name)] if ns.name else state.list_containers()
    recs = [r for r in recs if r and _is_running(r)]
    if not recs:
        log_err("no running containers")
        return 1
    print(f"{'NAME':<20}{'CPU throttled(us)':<20}{'OOM kill':<12}MEMORY(current)")
    for _ in range(1 if ns.no_stream else 5):
        for r in recs:
            data = monitor.collect(r["name"])
            print(f"{r['name']:<20}{str(data['throttled']):<20}"
                  f"{str(data['oom']):<12}{data['mem']}")
        if not ns.no_stream:
            time.sleep(1)
    return 0


def images(ns: object) -> int:
    """images 命令：列出本地镜像；-q 只输出 ID。"""
    recs = state.list_images()
    if not recs:
        print("no images")
        return 0
    if ns.quiet:
        for r in recs:
            print(r["id"])
        return 0
    print(f"{'REPOSITORY':<24}{'TAG':<16}{'IMAGE ID':<14}{'CREATED':<22}SIZE")
    for r in recs:
        tag = r.get("tag", "")
        repo, _, ver = tag.rpartition(":")
        print(f"{repo:<24}{ver:<16}{r.get('id', ''):<14}{r.get('created', ''):<22}"
              f"{r.get('size', '-')}")
    return 0


def network(ns: object) -> int:
    """network 命令：ls/create/inspect/rm 管理自定义网络定义。"""
    if ns.action == "ls":
        rows = state.list_networks() or [{"name": "bridge", "driver": "bridge"},
                                         {"name": "none", "driver": "null"}]
        print(f"{'NAME':<20}DRIVER")
        for r in rows:
            print(f"{r['name']:<20}{r.get('driver', '-')}")
    elif ns.action == "create":
        state.save_network(ns.name, {"name": ns.name, "driver": "bridge"})
        print(ns.name)
    elif ns.action == "inspect":
        r = next((x for x in state.list_networks() if x["name"] == ns.name), None)
        print(json.dumps(r or {"name": ns.name, "driver": "bridge"}, indent=2))
    elif ns.action == "rm":
        for n in ns.names:
            state.delete_network(n)
            print(n)
    return 0


def volume(ns: object) -> int:
    """volume 命令：ls/create/inspect/rm 管理数据卷目录。"""
    if ns.action == "ls":
        print("NAME")
        for n in state.list_volumes():
            print(n)
    elif ns.action == "create":
        name = ns.name or state.new_id()
    if not sys.platform.startswith("linux"):
        raise RuntimeError("容器需要 Linux，请使用 Ubuntu 或 WSL2")
        state.save_volume(name, {})
        print(name)
    elif ns.action == "inspect":
        print(json.dumps({"name": ns.name, "path": state._d("volumes", ns.name)}, indent=2))
    elif ns.action == "rm":
        for n in ns.names:
            state.delete_volume(n)
            print(n)
    return 0


def info() -> int:
    """info 命令：输出系统与运行时信息（类似 docker info）。"""
    data = {
        "Server Version": "1.1.0",
        "Storage Driver": "rootfs-directory",
        "Cgroup Driver": "cgroupfs (v2)",
        "Operating System": sys.platform,
        "Kernel Version": os.uname().release if hasattr(os, "uname") else "unavailable",
        "Minibox Home": state.home(),
        "Containers": len(state.list_containers()),
        "Images": len(state.list_images()),
    }
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def version() -> int:
    """version 命令：输出版本信息。"""
    print("MiniBox version 1.1.0")
    print(" API version: 1.0")
    print(" Python:", sys.version.split()[0])
    return 0


def events_cmd() -> int:
    """events 命令：打印事件流（容器的创建/启动/停止/死亡等）。"""
    for line in state.events():
        print(line)
    return 0


def legacy_list() -> int:
    """兼容旧版：列出所有容器。"""
    return ps(SimpleNamespace(all=True, quiet=False))


def legacy_cleanup(name: str) -> int:
    """兼容旧版：强制清理指定容器。"""
    return rm(SimpleNamespace(names=[name], force=True))
