"""每个容器使用独立写副本。设备由 bootstrap 在 tmpfs 中创建。"""
import os
import re
import shutil
from pathlib import Path

from . import state


def path_for(key):
    if not re.fullmatch("[a-f0-9]{12}", key):
        raise ValueError("invalid snapshot id")
    return Path(state.home()) / "snapshots" / key


def prepare(rec, source):
    src = Path(source).resolve(strict=True)
    dst = path_for(rec["id"])
    if src == Path(src.anchor) or src in dst.resolve().parents:
        raise ValueError("rootfs 不能包含状态目录")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.mkdir(mode=0o700)
    try:
        def exclude(path, entries):
            return {"dev", "proc", ".oldroot"} if Path(path) == src else set()

        shutil.copytree(src, dst / "rootfs", symlinks=True, ignore=exclude)
        for name in ("dev", "proc"):
            (dst / "rootfs" / name).mkdir()
    except BaseException:
        shutil.rmtree(dst)
        raise
    rec.update(rootfs=str(dst / "rootfs"), private_root=True)


def discard(rec):
    if not rec.get("private_root"):
        return
    dst = path_for(rec["id"])
    if str(dst / "rootfs") != rec["rootfs"] or dst.is_symlink():
        raise ValueError("snapshot identity mismatch")
    if dst.exists():
        shutil.rmtree(dst)


def inside(root, path):
    base = Path(root).resolve(strict=True)
    target = (base / path.lstrip("/")).resolve()
    if not target.is_relative_to(base):
        raise ValueError("路径超出容器文件系统")
    return os.fspath(target)
