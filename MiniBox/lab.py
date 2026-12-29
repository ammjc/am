"""MiniBox 隔离实验。默认仅使用临时文件，--linux 额外采集内核证据。"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from minibox import cgroup, snapshot, state
from minibox.util import is_pid_alive

ROOT = Path(__file__).resolve().parent
NAMESPACES = ("pid", "mnt", "uts", "ipc", "net")


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def portable():
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MINIBOX_HOME": tmp + "/data"}):
        src = Path(tmp) / "image"
        src.mkdir()
        original = src / "version.txt"
        original.write_bytes(b"MiniBox/base\n")
        before = digest(original)
        a, b = (dict(id=state.new_id()) for _ in range(2))
        for rec in (a, b):
            snapshot.prepare(rec, src)
        left, right = (Path(r["rootfs"]) / original.name for r in (a, b))
        left.write_bytes(b"MiniBox/writer-A\n")
        hashes = [digest(p) for p in (original, left, right)]
        independent = hashes[0] == hashes[2] == before != hashes[1]
        snapshot.discard(a)
        preserved = not left.exists() and digest(right) == before and digest(original) == before
        snapshot.discard(b)

        def create(i):
            try:
                state.reserve_container({"name": "same", "writer": i})
                return i
            except RuntimeError:
                return None

        with ThreadPoolExecutor(max_workers=12) as pool:
            winners = [i for i in pool.map(create, range(12)) if i is not None]
        record = state.load_container("same")
        return {"before": before, "hashes": hashes, "writers": 12, "accepted": len(winners),
                "checks": [independent, preserved, len(winners) == 1 and
                           record is not None and record.get("writer") == winners[0]]}


def doctor():
    root = Path(cgroup.CGROUP_ROOT)
    controllers = root / "cgroup.controllers"
    available = controllers.read_text().split() if controllers.is_file() else []
    checks = {
        "Linux": sys.platform.startswith("linux"),
        "Python ≥ 3.10": sys.version_info >= (3, 10),
        "root": getattr(os, "geteuid", lambda: -1)() == 0,
        "cpu / memory / pids": {"cpu", "memory", "pids"}.issubset(available),
        "cgroup v2 可写": os.access(root, os.W_OK),
        "busybox": bool(shutil.which("busybox")),
        "unshare": bool(shutil.which("unshare")),
        "libcap": False,
    }
    if checks["Linux"]:
        try:
            from minibox import cap
            checks["libcap"] = bool(cap.libcap)
        except OSError:
            pass
    for name, ok in checks.items():
        print("OK  " if ok else "缺少", name)
    return all(checks.values())


def counters(box):
    stats = dict(line.split() for line in (box / "cpu.stat").read_text().splitlines())
    return [time.monotonic_ns(), int(stats["usage_usec"]), int(stats["throttled_usec"]),
            int((box / "memory.current").read_text()), int((box / "pids.current").read_text())]


def trial(quota, samples):
    name = "lab-" + state.new_id()
    cli = [sys.executable, "minibox.py"]
    box = Path(cgroup._box_dir(name))
    if state.load_container(name) or box.exists():
        raise RuntimeError("实验名冲突")
    try:
        # 内部超时独立于宿主采样进程，限制意外中断时的负载时长。
        subprocess.run([*cli, "run", "-d", "--name", name, "--network", "none",
                        "--cpus", str(quota), "-m", "64m", "--pids-limit", "16", "busybox",
                        "/bin/busybox", "timeout", "-s", "KILL", "20", "/bin/sh", "-c",
                        "while :; do :; done"], check=True, cwd=ROOT, timeout=30)
        rec = state.load_container(name)
        pid = rec["init_pid"]
        if not is_pid_alive(pid, rec.get("init_ticks")):
            raise RuntimeError("init 已退出")
        ns = {k: [os.readlink(f"/proc/{who}/ns/{k}") for who in ("self", pid)] for k in NAMESPACES}
        limits = [(box / key).read_text().strip() for key in ("cpu.max", "memory.max", "pids.max")]
        membership = str(pid) in (box / "cgroup.procs").read_text().split()
        time.sleep(0.3)
        raw = [counters(box)]
        for _ in range(samples):
            time.sleep(0.25)
            raw.append(counters(box))
        if not is_pid_alive(pid, rec["init_ticks"]):
            raise RuntimeError("采样期间进程退出")
        elapsed = (raw[-1][0] - raw[0][0]) / 1e9
        avg = (raw[-1][1] - raw[0][1]) / elapsed / 1e6
        return dict(quota=quota, name=name, pid=pid, ns=ns, limits=limits, member=membership,
                    raw=raw, mean=round(avg, 4), elapsed=round(elapsed, 3),
                    throttle=raw[-1][2] - raw[0][2])
    finally:
        if state.load_container(name):
            subprocess.run([*cli, "rm", "-f", name], cwd=ROOT, check=True, timeout=15)
        if box.exists():
            raise RuntimeError("实验 cgroup 未清理：" + name)


def valid_trial(t):
    return (t["member"] and all(t["ns"][k][0] != t["ns"][k][1] for k in NAMESPACES)
            and t["limits"] == [f'{int(t["quota"]*100000)} 100000', "67108864", "16"]
            and t["throttle"] > 0 and 0 < t["mean"] <= t["quota"] + 0.08)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--doctor", action="store_true")
    group.add_argument("--linux", action="store_true")
    parser.add_argument("--samples", type=int, choices=range(8, 41), default=16)
    args = parser.parse_args()
    if args.doctor or args.linux:
        ready = doctor()
        if args.doctor or not ready:
            return 0 if ready else 2
    report = dict(schema="minibox-lab/1", at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  os=platform.system(), kernel=platform.release(), python=platform.python_version(),
                  files=portable(), trials=[])
    passed = all(report["files"]["checks"])
    print("临时文件与并发登记", report["files"]["checks"])
    if args.linux:
        for quota in (0.25, 0.75):
            t = trial(quota, args.samples)
            report["trials"].append(t)
            print(f'{quota:.2f} 核 → 平均 {t["mean"]:.3f} 核，节流 {t["throttle"]} μs')
        a, b = report["trials"]
        passed = passed and valid_trial(a) and valid_trial(b) and b["mean"] > a["mean"]
    folder = ROOT / "evidence"
    folder.mkdir(exist_ok=True)
    path = folder / ("linux.json" if args.linux else "portable.json")
    state._atomic_write(str(path), json.dumps(report, ensure_ascii=False, indent=2))
    print("已保存" if passed else "存在未通过项，请检查", path)
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print("实验中止，未写入新报告。", e, file=sys.stderr)
        sys.exit(2)
