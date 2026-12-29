"""单机实验网桥。独占地址租约，显式发布 TCP 端口，不更改宿主转发策略。"""
import subprocess
from pathlib import Path
from . import state

BRIDGE = "minibox-br0"


def _run(*argv):
    try:
        return subprocess.run(list(argv), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def lease(name):
    base = Path(state.home()) / "leases"
    base.mkdir(parents=True, exist_ok=True)
    for i in range(2, 255):
        try:
            with (base / str(i)).open("x") as f:
                f.write(name)
            return f"10.0.0.{i}"
        except FileExistsError:
            continue
    raise RuntimeError("bridge 地址已耗尽")


def _names(name):
    import hashlib
    key = hashlib.sha256(name.encode()).hexdigest()[:10]
    return "mbh" + key, "mbg" + key


def init(name, pid, ip):
    host, guest = _names(name)
    enter = ("nsenter", "-t", str(pid), "-n", "ip")
    if not _run("ip", "link", "show", BRIDGE):
        _run("ip", "link", "add", BRIDGE, "type", "bridge")
    _run("ip", "addr", "add", "10.0.0.1/24", "dev", BRIDGE)
    steps = [
        ("ip", "link", "set", BRIDGE, "up"),
        ("ip", "link", "add", host, "type", "veth", "peer", "name", guest),
        ("ip", "link", "set", host, "master", BRIDGE),
        ("ip", "link", "set", host, "up"),
        ("ip", "link", "set", guest, "netns", str(pid)),
        (*enter, "addr", "add", ip + "/24", "dev", guest),
        (*enter, "link", "set", guest, "up"),
        (*enter, "link", "set", "lo", "up"),
        (*enter, "route", "add", "default", "via", "10.0.0.1"),
    ]
    return all(_run(*argv) for argv in steps)


def _rule(action, ip, host, guest):
    return _run("iptables", "-t", "nat", action, "PREROUTING", "-p", "tcp",
                "-m", "addrtype", "--dst-type", "LOCAL", "--dport", str(int(host)),
                "-j", "DNAT", "--to-destination", f"{ip}:{int(guest)}")


def publish(ip, ports):
    for host, guest in ports.items():
        if not _rule("-A", ip, host, guest):
            raise RuntimeError("端口映射失败，请检查 iptables")


def cleanup(rec):
    ip = rec.get("bridge_ip")
    if not ip:
        return
    lease_file = Path(state.home()) / "leases" / str(int(ip.split(".")[-1]))
    try:
        if lease_file.read_text() != rec["name"]:
            return
        for host, guest in rec.get("ports", {}).items():
            _rule("-D", ip, host, guest)
        _run("ip", "link", "del", _names(rec["name"])[0])
        lease_file.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    rec.pop("bridge_ip", None)
