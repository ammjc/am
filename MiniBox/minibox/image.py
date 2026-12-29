"""镜像管理：镜像 = 一个 rootfs 目录 + 一个 config.json。

支持从 MiniBoxfile 构建（FROM / RUN / COPY / ENV / WORKDIR / CMD / ENTRYPOINT），
也支持把运行中的容器 commit 成新镜像。
不做 OCI 分层与 registry 分发——这是课程项目有意保留的边界，
把机制透明地留给课堂验证（Docker 用 overlay2 分层，我们就是整目录复制）。
"""
import json
import os
import shlex
import shutil
import subprocess

from . import state, snapshot

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rootfs_of(meta: dict) -> str:
    """取镜像元数据里的 rootfs 路径。"""
    return meta.get("rootfs", "")


def ensure_base(tag: str = "busybox:latest") -> dict:
    """首次运行时自动用 busybox-static 生成基础镜像。

    直接调用 scripts/make_rootfs.sh 造一个最小根文件系统，
    省去从仓库拉取镜像的步骤（我们不做 registry）。
    """
    meta = state.load_image(tag)
    if meta and os.path.isdir(rootfs_of(meta)):
        return meta
    script = os.path.join(PROJECT_ROOT, "scripts", "make_rootfs.sh")
    if not os.path.exists(script):
        raise RuntimeError(f"base image {tag} missing and make_rootfs.sh not found")
    d = state.image_dir(tag)
    rootfs = os.path.join(d, "rootfs")
    os.makedirs(rootfs, exist_ok=True)
    r = subprocess.run(["bash", script, rootfs], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"build base image failed: {r.stderr.strip()}")
    return state.save_image(tag, {
        "rootfs": rootfs,
        "command": ["/bin/sh"],
        "env": {},
        "workdir": "/",
        "base": "",
    })


def resolve(tag_or_path: str, auto_base: bool = True) -> dict:
    """解析镜像名 -> 元数据；也接受直接给出 rootfs 目录（兼容旧 --rootfs 用法）。"""
    if os.path.isdir(tag_or_path):
        # 把本地目录当镜像：默认命令 /bin/sh。
        return {
            "tag": tag_or_path,
            "rootfs": os.path.abspath(tag_or_path),
            "command": ["/bin/sh"],
            "env": {},
            "workdir": "/",
        }
    meta = state.load_image(tag_or_path)
    if meta and os.path.isdir(rootfs_of(meta)):
        return meta
    if auto_base and (tag_or_path in ("busybox", "busybox:latest")):
        return ensure_base()
    raise RuntimeError(f"image not found: {tag_or_path}")


def _copytree(src: str, dst: str) -> None:
    """递归复制目录，保留符号链接（不用 shutil.copytree 以免跟随链接出问题）。"""
    os.makedirs(dst, exist_ok=True)
    for entry in os.listdir(src):
        s, d = os.path.join(src, entry), os.path.join(dst, entry)
        if os.path.isdir(s) and not os.path.islink(s):
            _copytree(s, d)
        elif os.path.islink(s):
            if os.path.lexists(d):
                os.unlink(d)
            os.symlink(os.readlink(s), d)
        else:
            shutil.copy2(s, d)


def _parse_value(raw: str) -> list[str]:
    """解析 CMD/ENTRYPOINT 的值：支持 JSON 数组格式和 shell 分割格式。"""
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        try:
            v = json.loads(raw)
            if isinstance(v, list):
                return [str(x) for x in v]
        except ValueError:
            pass
    return shlex.split(raw)


def _human_size(path: str) -> str:
    """统计目录总大小并转成易读格式（B/KB/MB）。"""
    total = 0
    for base, _, names in os.walk(path):
        for n in names:
            p = os.path.join(base, n)
            if not os.path.islink(p):
                try:
                    total += os.path.getsize(p)
                except OSError:
                    pass
    if total < 1024:
        return f"{total}B"
    if total < 1024 * 1024:
        return f"{total / 1024:.1f}KB"
    return f"{total / 1024 / 1024:.1f}MB"


def build(tag: str, context: str) -> dict:
    """按 MiniBoxfile 的指令逐行构建镜像。

    每条指令作用于一个新 rootfs 目录：
        FROM       复制基础镜像的 rootfs
        RUN        chroot 进 rootfs 执行命令（如 apk/apt 安装软件）
        COPY       从构建上下文复制文件进 rootfs
        ENV        记录环境变量
        WORKDIR    记录并创建工作目录
        CMD/ENTRYPOINT  设置默认启动命令
        LABEL      附加标签
    """
    context = os.path.abspath(context)
    df = os.path.join(context, "MiniBoxfile")
    if not os.path.exists(df):
        df = os.path.join(context, "Dockerfile")  # 兼容 Dockerfile 写法
    if not os.path.exists(df):
        raise RuntimeError(f"no MiniBoxfile in {context}")

    meta = {"command": ["/bin/sh"], "env": {}, "workdir": "/", "base": ""}
    d = state.image_dir(tag)
    rootfs = os.path.join(d, "rootfs")
    if os.path.exists(rootfs):
        shutil.rmtree(rootfs)
    os.makedirs(rootfs, exist_ok=True)

    # 读指令行：忽略空行和 # 注释。
    with open(df, encoding="utf-8") as f:
        lines = [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]

    for line in lines:
        op, _, arg = line.partition(" ")
        op, arg = op.upper(), arg.strip()
        if op == "FROM":
            base = resolve(arg)
            _copytree(rootfs_of(base), rootfs)
            meta["base"] = arg
            meta["workdir"] = base.get("workdir", "/")
            meta["command"] = list(base.get("command", ["/bin/sh"]))
            meta["env"] = dict(base.get("env", {}))
        elif op == "RUN":
            # chroot 把根目录切到 rootfs，命令在里面执行，实现"在镜像里装软件"。
            r = subprocess.run(["chroot", rootfs, "/bin/sh", "-c", arg])
            if r.returncode != 0:
                raise RuntimeError(f"RUN failed: {arg}")
        elif op == "COPY":
            parts = arg.split()
            if len(parts) < 2:
                raise RuntimeError(f"bad COPY: {arg}")
            src = snapshot.inside(context, parts[0])
            dst = snapshot.inside(rootfs, parts[1])
            if not os.path.exists(src):
                raise RuntimeError(f"COPY source missing: {src}")
            if os.path.isdir(src):
                _copytree(src, dst)
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
        elif op in ("ENV",):
            k, _, v = arg.partition("=")
            if not _:
                parts = arg.split(None, 1)
                k, v = (parts[0], parts[1]) if len(parts) == 2 else (arg, "")
            meta["env"][k.strip()] = v.strip()
        elif op == "WORKDIR":
            meta["workdir"] = arg
            os.makedirs(snapshot.inside(rootfs, arg), exist_ok=True)
        elif op in ("CMD", "ENTRYPOINT"):
            meta["command"] = _parse_value(arg)
        elif op == "LABEL":
            k, _, v = arg.partition("=")
            meta.setdefault("labels", {})[k.strip()] = v.strip()
        else:
            raise RuntimeError(f"unsupported instruction: {op}")

    meta["rootfs"] = rootfs
    meta["size"] = _human_size(rootfs)
    saved = state.save_image(tag, meta)
    state.event("build", tag, meta.get("base", ""))
    return saved


def commit(container_name: str, tag: str) -> dict:
    """把容器当前 rootfs 快照成一个新镜像（对应 docker commit）。"""
    rec = state.load_container(container_name)
    if not rec:
        raise RuntimeError(f"no such container: {container_name}")
    src = rec["rootfs"]
    if not os.path.isdir(src):
        raise RuntimeError(f"rootfs missing: {src}")
    d = state.image_dir(tag)
    rootfs = os.path.join(d, "rootfs")
    if os.path.exists(rootfs):
        shutil.rmtree(rootfs)
    _copytree(src, rootfs)
    meta = {
        "rootfs": rootfs,
        "command": rec.get("command", ["/bin/sh"]),
        "env": rec.get("env", {}),
        "workdir": rec.get("workdir", "/"),
        "base": rec.get("image", ""),
        "size": _human_size(rootfs),
    }
    saved = state.save_image(tag, meta)
    state.event("commit", container_name, tag)
    return saved


def remove(tag: str) -> bool:
    """删除镜像（对应 docker rmi）。"""
    if not state.delete_image(tag):
        raise RuntimeError(f"no such image: {tag}")
    state.event("rmi", tag)
    return True
