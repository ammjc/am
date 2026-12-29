"""子进程先等待父进程完成 cgroup 归属及网络配置，再进入用户命令。"""
import json
import os
import socket
import sys

from . import cap, ns


def main():
    cfg = json.loads(os.environ.pop("MINIBOX_CONFIG"))
    with socket.socket(fileno=cfg["gate"]) as gate:
        gate.settimeout(15)
        gate.set_inheritable(False)
        gate.sendall(b"I")
        if gate.recv(1) != b"G":
            return 125
        try:
            ns.bootstrap(cfg["rootfs"], cfg["hostname"], cfg["volumes"])
            cap.drop()
            os.chdir(cfg["workdir"])
            env = {"PATH": "/bin:/sbin:/usr/bin:/usr/sbin", "HOME": "/",
                   "HOSTNAME": cfg["hostname"], **cfg["env"]}
            command = cfg["command"]
            gate.sendall(b"R")
            os.execvpe(command[0], command, env)
        except (OSError, ValueError) as exc:
            print(f"[bootstrap] {exc}", file=sys.stderr, flush=True)
            return 126


if __name__ == "__main__":
    sys.exit(main())
