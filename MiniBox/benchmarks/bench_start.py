"""端到端 wall time，含 CLI、创建、执行和回收；失败样本不参与分位数。"""
import argparse
import csv
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def measure(argv, count):
    result = []
    for _ in range(count):
        start = time.perf_counter_ns()
        try:
            p = subprocess.run(argv, cwd=ROOT, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=30, text=True)
            error = p.stderr.strip()[-240:] or f"exit {p.returncode}"
            ok = p.returncode == 0
        except (OSError, subprocess.TimeoutExpired) as exc:
            ok, error = False, str(exc)
        ms = (time.perf_counter_ns() - start) / 1e6
        result.append((ok, round(ms, 4), "" if ok else error))
        if not ok:
            break
    return result


def summary(rows):
    values = sorted(ms for ok, ms, _ in rows if ok)
    if not values:
        return "", ""
    return statistics.median(values), values[math.ceil(0.95 * len(values)) - 1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("n", nargs="?", type=int, default=20)
    parser.add_argument("--docker", action="store_true", help="额外测试本地已有的 busybox 镜像")
    args = parser.parse_args()
    if not 1 <= args.n <= 1000 or not (ROOT / "rootfs/bin/true").is_symlink():
        parser.error("需要 1..1000 次和已生成的 rootfs，请先运行 scripts/make_rootfs.sh")
    jobs = {"fork_exec": ["/bin/true"],
            "minibox": [sys.executable, "minibox.py", "run", "--rm", "--network", "none",
                        "--rootfs", "./rootfs", "--", "/bin/true"]}
    if args.docker:
        if not shutil.which("docker"):
            parser.error("未安装 docker")
        jobs["docker"] = ["docker", "run", "--pull=never", "--rm", "--network", "none",
                          "busybox", "/bin/true"]
    folder = ROOT / "evidence"
    folder.mkdir(exist_ok=True)
    failed = False
    with (folder / "perf.csv").open("w", newline="") as out, (folder / "samples.csv").open("w", newline="") as raw:
        w, r = csv.writer(out), csv.writer(raw)
        w.writerow(["object", "p50_ms", "p95_ms", "success", "failed", "planned"])
        r.writerow(["object", "sample", "ok", "ms", "error"])
        for name, cmd in jobs.items():
            rows = measure(cmd, args.n)
            for i, row in enumerate(rows, 1):
                r.writerow([name, i, *row])
            count = sum(ok for ok, _, _ in rows)
            complete = count == args.n
            failed |= not complete
            q = summary(rows) if complete else ("", "")
            w.writerow([name, *q, count, len(rows)-count, args.n])
            print(name, count, "/", args.n, "P50/P95 (ms)", q if complete else rows[-1][-1])
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
